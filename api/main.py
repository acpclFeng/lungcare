# -*- coding: utf-8 -*-
"""肺影随访 · FastAPI 服务层

只做“服务”这件事：接收两张 ROI 图片 -> 调推理后端 -> 调决策层 -> 落库 / 出报告 / 查询。

设计边界（重要）：
    * 决策逻辑（阈值、三档分流、措辞）统一来自 api/decide.py，纯标准库、零依赖；
      服务层绝不 import api/infer.py（那是离线科研层，依赖 torch，容器里没有）。
    * 模型推理走 onnxruntime 加载 model/lung.onnx，整个预处理 + TTA 都在计算图内，
      服务层只负责把「上传的图片」拼成模型需要的 (B,2,16,64,64) 张量。
    * 没有模型 / 想离线演示时，用 INFER_BACKEND=stub 降级到确定性伪概率。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

# 服务端唯一允许依赖的决策逻辑（纯标准库），注意：这里绝不 import api.infer
from api import auth, cache, clinical, llm
from api.decide import THR, reason_text, triage, triage_cn

# --------------------------------------------------------------------------- #
# 路径与基础配置
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent.parent          # 仓库根目录
MODEL_PATH = BASE_DIR / "model" / "lung.onnx"              # 端到端 ONNX 模型
META_PATH = BASE_DIR / "model" / "lung.json"               # 模型元信息（T / n_views）
WEB_INDEX = BASE_DIR / "web" / "index.html"                # 前端占位页
DATA_DIR = BASE_DIR / "data"
CASES_DIR = DATA_DIR / "cases"                             # 演示病例（tools/pick_cases.py 生成）

_CASE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _safe_case(case: str) -> str:
    """病例名只允许字母、数字、- 和 _，挡住 ../ 之类的路径穿越。"""
    if not _CASE_RE.fullmatch(case or ""):
        raise HTTPException(status_code=400, detail="病例名只能由字母、数字、- 与 _ 组成")
    return case

# 推理后端：onnx（默认，需模型文件）或 stub（无模型演示）
INFER_BACKEND = os.getenv("INFER_BACKEND", "onnx").strip().lower()

# 元信息（可选）：温度 T、视图数 n_views 以 lung.json 为准，缺省回落到默认值。
_META: dict = {}
try:
    if META_PATH.exists():
        _META = json.loads(META_PATH.read_text(encoding="utf-8"))
except Exception:  # 元信息损坏不应阻断服务启动
    _META = {}

T_DEFAULT = float(_META.get("T", 1.5))          # 温度缩放系数（图外做，便于换院调参）
N_VIEWS = int(_META.get("n_views", 18))         # 18 = 3 切片 × 2 时点 × 3 视场

DISCLAIMER = "本结果由算法生成，仅供临床参考，最终诊断以医师意见为准。"


# --------------------------------------------------------------------------- #
# 持久化：sqlite（默认，零依赖）或 MySQL / RDS（DATABASE_URL=mysql://...）
# --------------------------------------------------------------------------- #
_DB_PATH_CACHE: str | None = None


def _db_kind() -> str:
    """mysql = 走华为云 RDS；sqlite = 走本地文件。"""
    url = os.getenv("DATABASE_URL", "").strip().lower()
    return "mysql" if url.startswith(("mysql://", "mysql+pymysql://")) else "sqlite"


class _MySQLConn:
    """把 pymysql 连接包装成和 sqlite3.Connection 一样的用法。

    只做两件事：占位符 `?` 翻译成 `%s`、把 executescript 拆成逐条执行。
    业务代码不必知道自己连的是 sqlite 还是 RDS，这是当初预留 DATABASE_URL 的意义。
    """

    def __init__(self, raw):
        self._raw = raw

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("?", "%s")

    def execute(self, sql: str, params=()):
        cur = self._raw.cursor()
        cur.execute(self._sql(sql), params)
        return _Cursor(cur)

    def executescript(self, script: str) -> None:
        cur = self._raw.cursor()
        for stmt in script.split(";"):
            if stmt.strip():
                cur.execute(stmt)

    def commit(self) -> None:
        self._raw.commit()

    def close(self) -> None:
        self._raw.close()


class _Row(dict):
    """同时支持 row["col"] 与 row[0]（按 SELECT 列顺序），对齐 sqlite3.Row 的两种取法。"""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _Cursor:
    """包装 pymysql DictCursor，把每行转成 _Row；业务代码不必区分 sqlite/MySQL 的取值写法。"""

    def __init__(self, cur):
        self._cur = cur

    @staticmethod
    def _wrap(row):
        return None if row is None else _Row(row)

    def execute(self, sql, params=()):
        self._cur.execute(sql, params)
        return self

    def executemany(self, sql, seq):
        self._cur.executemany(sql, seq)
        return self

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()]

    def fetchmany(self, n=1):
        return [self._wrap(r) for r in self._cur.fetchmany(n)]

    def __iter__(self):
        return iter(self.fetchall())

    def close(self):
        self._cur.close()

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description


def _resolve_db_path() -> str:
    """解析 DATABASE_URL，返回 sqlite 文件路径。

    支持：
        * 未设置            -> <仓库>/data/app.db
        * 普通文件路径      -> 原样使用
        * sqlite:///abs.db  -> 去掉 scheme
        * 其它 scheme       -> 抛错并提示在此处接入（MySQL / RDS 的扩展点）
    """
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        path = DATA_DIR / "app.db"
    elif url.startswith("sqlite:///"):
        path = Path(url[len("sqlite:///"):])
    elif url.startswith("sqlite://"):
        path = Path(url[len("sqlite://"):])
    elif "://" in url:
        scheme = url.split("://", 1)[0]
        raise RuntimeError(
            f"DATABASE_URL 协议 {scheme!r} 暂未实现；当前支持 sqlite 与 mysql（RDS）。"
        )
    else:
        path = Path(url)

    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def db_path() -> str:
    global _DB_PATH_CACHE
    if _DB_PATH_CACHE is None:
        _DB_PATH_CACHE = _resolve_db_path()
    return _DB_PATH_CACHE


def _connect():
    """按 DATABASE_URL 选择驱动；每次操作一个连接，请求内自洽。"""
    if _db_kind() == "mysql":
        import pymysql  # 只在接 RDS 时才需要这个依赖
        import pymysql.cursors

        url = os.getenv("DATABASE_URL", "").strip()
        host, port, user, password, dbname = _parse_mysql_url(url)
        raw = pymysql.connect(
            host=host, port=port, user=user, password=password, database=dbname,
            charset="utf8mb4", autocommit=False,
            cursorclass=pymysql.cursors.DictCursor, connect_timeout=5,
        )
        return _MySQLConn(raw)

    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    return conn


def _parse_mysql_url(url: str) -> tuple[str, int, str, str, str]:
    """解析 mysql://user:pass@host:3306/db 形式的连接串。"""
    from urllib.parse import unquote, urlparse

    parsed = urlparse(url.replace("mysql+pymysql://", "mysql://", 1))
    if not parsed.hostname or not parsed.path:
        raise RuntimeError("DATABASE_URL 格式应为 mysql://user:password@host:3306/dbname")
    return (
        parsed.hostname,
        parsed.port or 3306,
        unquote(parsed.username or ""),
        unquote(parsed.password or ""),
        parsed.path.lstrip("/"),
    )


@contextmanager
def get_conn():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """建表（幂等）。visits 存随访记录，reports 存报告版本（version 按患者自增）。"""
    if _db_kind() == "mysql":
        visits_ddl = """
            CREATE TABLE IF NOT EXISTS visits (
                id              BIGINT AUTO_INCREMENT PRIMARY KEY,
                patient_id      VARCHAR(64)  NOT NULL,
                p_cal           DOUBLE       NOT NULL,
                lo              DOUBLE       NOT NULL,
                hi              DOUBLE       NOT NULL,
                tier            VARCHAR(32)  NOT NULL,
                interval_months INT,
                reason          TEXT,
                p_views         TEXT,
                model           VARCHAR(64),
                demo            TINYINT      NOT NULL DEFAULT 0,
                created_at      VARCHAR(32)  NOT NULL,
                INDEX idx_visits_pid (patient_id, id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS reports (
                id          BIGINT AUTO_INCREMENT PRIMARY KEY,
                patient_id  VARCHAR(64) NOT NULL,
                version     INT         NOT NULL,
                report_text MEDIUMTEXT  NOT NULL,
                demo        TINYINT     NOT NULL DEFAULT 0,
                created_at  VARCHAR(32) NOT NULL,
                INDEX idx_reports_pid (patient_id, version)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS nodule_followups (
                id          BIGINT AUTO_INCREMENT PRIMARY KEY,
                case_id     VARCHAR(64) NOT NULL,
                exam_date   VARCHAR(16) NOT NULL,
                diameter_mm DOUBLE      NOT NULL,
                reader      VARCHAR(32) NOT NULL,
                source      VARCHAR(16) NOT NULL DEFAULT 'doctor',
                created_at  VARCHAR(32) NOT NULL,
                INDEX idx_fu_case (case_id, exam_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS audit_log (
                id      BIGINT AUTO_INCREMENT PRIMARY KEY,
                ts      VARCHAR(32) NOT NULL,
                actor   VARCHAR(32) NOT NULL,
                action  VARCHAR(32) NOT NULL,
                subject VARCHAR(64) NOT NULL,
                detail  VARCHAR(400),
                INDEX idx_audit_ts (id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """
    else:
        visits_ddl = """
            CREATE TABLE IF NOT EXISTS visits (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id      TEXT    NOT NULL,
                p_cal           REAL    NOT NULL,
                lo              REAL    NOT NULL,
                hi              REAL    NOT NULL,
                tier            TEXT    NOT NULL,
                interval_months INTEGER,
                reason          TEXT,
                p_views         TEXT,
                model           TEXT,
                demo            INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_visits_pid ON visits (patient_id, id);
            CREATE TABLE IF NOT EXISTS reports (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id  TEXT    NOT NULL,
                version     INTEGER NOT NULL,
                report_text TEXT    NOT NULL,
                demo        INTEGER NOT NULL DEFAULT 0,
                created_at  TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_reports_pid ON reports (patient_id, version);
            CREATE TABLE IF NOT EXISTS nodule_followups (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id     TEXT    NOT NULL,
                exam_date   TEXT    NOT NULL,
                diameter_mm REAL    NOT NULL,
                reader      TEXT    NOT NULL,
                source      TEXT    NOT NULL DEFAULT 'doctor',
                created_at  TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_fu_case ON nodule_followups (case_id, exam_date);
            CREATE TABLE IF NOT EXISTS audit_log (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                ts      TEXT NOT NULL,
                actor   TEXT NOT NULL,
                action  TEXT NOT NULL,
                subject TEXT NOT NULL,
                detail  TEXT
            );
        """
    with get_conn() as c:
        c.executescript(visits_ddl)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── 鉴权（AUTH_ENABLED=1 时生效，默认关闭以便演示） ────────────────────────

def ensure_users() -> None:
    """建用户表并按需播两个演示账号。用懒建表而不是塞进 init_db，
    是因为 init_db 里 sqlite / mysql 两套 DDL 已经很长，鉴权表结构两边一致，
    单独一条 CREATE TABLE IF NOT EXISTS 更不容易改坏。"""
    with get_conn() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS users (
                   username VARCHAR(64) PRIMARY KEY,
                   pass_hash VARCHAR(255) NOT NULL,
                   role VARCHAR(16) NOT NULL,
                   created_at VARCHAR(32)
               )"""
        )
        row = c.execute("SELECT COUNT(*) FROM users").fetchone()
        if row and int(row[0]) == 0:
            for name, pwd, role in (("doctor", "demo1234", "doctor"),
                                    ("admin", "admin1234", "admin")):
                c.execute(
                    "INSERT INTO users (username, pass_hash, role, created_at) VALUES (?, ?, ?, ?)",
                    (name, auth.hash_password(pwd), role, _now()),
                )


def get_user(username: str) -> dict | None:
    with get_conn() as c:
        row = c.execute(
            "SELECT username, pass_hash, role FROM users WHERE username = ?", (username,)
        ).fetchone()
    if not row:
        return None
    return {"username": row[0], "pass_hash": row[1], "role": row[2]}


def current_user(request: Request) -> dict:
    """解析 Bearer token。未开启鉴权时返回一个匿名管理员，让演示与测试不受影响。"""
    if not auth.auth_enabled():
        return {"username": "demo", "role": "admin"}
    raw = request.headers.get("authorization", "")
    if not raw.lower().startswith("bearer "):
        raise HTTPException(401, "缺少令牌：请先 POST /api/login")
    try:
        payload = auth.decode_token(raw[7:].strip())
    except auth.TokenError as e:
        raise HTTPException(401, f"令牌无效：{e}") from None
    return {"username": str(payload.get("sub")), "role": str(payload.get("role"))}


def require_role(user: dict, need: str = "doctor") -> dict:
    if not auth.has_role(user, need):
        raise HTTPException(403, f"需要 {need} 角色")
    return user


def save_visit(patient_id: str, p_cal: float, lo: float, hi: float, tier: str,
               interval_months, reason: str, p_views: list, model: str, demo: bool) -> int:
    with get_conn() as c:
        cur = c.execute(
            """INSERT INTO visits
               (patient_id, p_cal, lo, hi, tier, interval_months, reason, p_views, model, demo, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (patient_id, p_cal, lo, hi, tier, interval_months, reason,
             json.dumps(p_views, ensure_ascii=False), model, 1 if demo else 0, _now()),
        )
        return int(cur.lastrowid)


def list_visits(patient_id: str) -> list[dict]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM visits WHERE patient_id = ? ORDER BY id DESC", (patient_id,)
        ).fetchall()
    return [_serialize_visit(r) for r in rows]


def latest_visit(patient_id: str) -> dict | None:
    with get_conn() as c:
        row = c.execute(
            "SELECT * FROM visits WHERE patient_id = ? ORDER BY id DESC LIMIT 1", (patient_id,)
        ).fetchone()
    return _serialize_visit(row) if row else None


def _serialize_visit(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["p_views"] = json.loads(d.get("p_views") or "[]")
    except Exception:
        d["p_views"] = []
    d["demo"] = bool(d.get("demo"))
    return d


def next_report_version(patient_id: str) -> int:
    with get_conn() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM reports WHERE patient_id = ?", (patient_id,)
        ).fetchone()
    return int(row["v"]) + 1


def save_report(patient_id: str, version: int, report_text: str, demo: bool) -> int:
    with get_conn() as c:
        cur = c.execute(
            """INSERT INTO reports (patient_id, version, report_text, demo, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (patient_id, version, report_text, 1 if demo else 0, _now()),
        )
        return int(cur.lastrowid)


def compute_stats() -> dict:
    with get_conn() as c:
        total = c.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]
        rows = c.execute("SELECT tier, COUNT(*) AS n FROM visits GROUP BY tier").fetchall()
        avg = c.execute("SELECT AVG(p_cal) AS a FROM visits").fetchone()["a"]
    tiers = {"high": 0, "mid": 0, "low": 0, "recheck_by_radiologist": 0}
    for r in rows:
        tiers[r["tier"]] = int(r["n"])
    return {
        "total": int(total),
        "tiers": tiers,
        "avg_p_cal": round(float(avg), 4) if avg is not None else None,
    }


# --------------------------------------------------------------------------- #
# 图片预处理：上传的 PNG/JPG -> 模型输入的单时点 ROI 张量 (16,64,64)
# --------------------------------------------------------------------------- #
def load_patch_from_image(file_bytes: bytes) -> np.ndarray:
    """把一张上传的截图转成模型要的 (16,64,64) float32 张量。

    步骤：PIL 转灰度 -> resize((64,64)) -> 归一化到 [0,1] -> 沿 z 轴 repeat 成 16 层。

    注意：真实场景应直接读取 DICOM / npy（保留真实 HU 值与实际的 16 个相邻切片），
    这里只是一个 Demo 简化，把单张 2D 截图复制成 16 层，用于打通链路。
    """
    from PIL import Image

    img = Image.open(io.BytesIO(file_bytes)).convert("L")   # 灰度
    img = img.resize((64, 64), Image.BILINEAR)              # 缩放到 64x64
    arr = np.asarray(img, dtype=np.float32) / 255.0         # 归一化到 [0,1]
    patch = np.repeat(arr[None, :, :], 16, axis=0)          # (16,64,64)
    return np.ascontiguousarray(patch, dtype=np.float32)


# --------------------------------------------------------------------------- #
# 推理后端：stub（确定性伪概率） / onnx（onnxruntime 加载 lung.onnx）
# --------------------------------------------------------------------------- #
class ModelUnavailable(RuntimeError):
    """onnx 模型缺失或加载失败。"""


_session = None
_session_lock = threading.Lock()


def _get_session():
    """懒加载 onnxruntime 会话（44MB 模型只加载一次）。"""
    global _session
    if _session is None:
        with _session_lock:
            if _session is None:
                if not MODEL_PATH.exists():
                    raise ModelUnavailable(
                        f"未找到模型文件 {MODEL_PATH.name}。"
                        f"请导出 model/lung.onnx，或设置 INFER_BACKEND=stub 使用演示模式。"
                    )
                import onnxruntime as ort
                _session = ort.InferenceSession(
                    str(MODEL_PATH), providers=["CPUExecutionProvider"]
                )
    return _session


def _interval(p_cal: float, p_views) -> tuple[float, float]:
    """由 18 个视图的概率分歧给出参考区间：half = 1.96 * sd / sqrt(n)。"""
    pv = np.asarray(p_views, dtype=np.float64)
    n = pv.size
    sd = float(pv.std(ddof=1)) if n > 1 else 0.0
    half = 1.96 * sd / math.sqrt(n) if n > 0 else 0.0
    lo = max(0.0, p_cal - half)
    hi = min(1.0, p_cal + half)
    return round(lo, 4), round(hi, 4)


def _onnx_predict(patch_t0: np.ndarray, patch_t1: np.ndarray):
    """两时点 ROI -> onnxruntime 推理 -> (p_cal, lo, hi, p_views)。

    计算链（与 lung.json 的 server_steps 一致）：
        logits(18,) -> mean -> /T -> sigmoid = p_cal
        p_views = sigmoid(logits/T)，用其标准差给出 lo/hi
    """
    sess = _get_session()
    # (2,16,64,64) 堆成一个样本 -> (1,2,16,64,64)
    roi = np.stack([patch_t0, patch_t1], axis=0)[None].astype(np.float32)
    logits = np.asarray(sess.run(None, {"roi": roi})[0][0], dtype=np.float64)  # (18,)

    logit_mean = float(logits.mean())
    p_cal = 1.0 / (1.0 + math.exp(-logit_mean / T_DEFAULT))
    p_views = 1.0 / (1.0 + np.exp(-logits / T_DEFAULT))

    lo, hi = _interval(p_cal, p_views)
    return round(p_cal, 4), lo, hi, [round(float(v), 4) for v in p_views]


def _stub_predict(data_t0: bytes, data_t1: bytes, patient_id: str):
    """确定性伪概率：md5(两张图字节 + patient_id) -> [0,1]，同样的输入永远同样的输出。"""
    h = hashlib.md5()
    h.update(data_t0)
    h.update(b"\x1fT0")
    h.update(data_t1)
    h.update(b"\x1fT1")
    h.update(patient_id.encode("utf-8"))
    digest = h.digest()

    seed = int.from_bytes(digest[:8], "big")
    p_cal = int.from_bytes(digest[8:16], "big") / float(1 << 64)             # [0,1]
    spread = 0.02 + 0.06 * (int.from_bytes(digest[16:20], "big") / float(1 << 32))
    rng = np.random.default_rng(seed)
    p_views = np.clip(rng.normal(p_cal, spread, size=N_VIEWS), 0.0, 1.0)

    lo, hi = _interval(p_cal, p_views)
    return round(float(p_cal), 4), lo, hi, [round(float(v), 4) for v in p_views]


# --------------------------------------------------------------------------- #
# 报告生成：盘古大模型（可降级到确定性模板）
# --------------------------------------------------------------------------- #
REPORT_SYSTEM_PROMPT = (
    "你是三甲医院影像科的报告助理，只负责把结构化结论改写成中文报告草稿。"
    "硬性规则：\n"
    "1. 只允许使用用户消息里给出的数字，禁止计算、推断或补充任何新的数值、百分比、日期；\n"
    "2. 不要给出最终诊断，不要使用「确诊」「排除」「一定是」等断言；\n"
    "3. 严格输出三行，每行以「影像所见：」「印象：」「建议：」开头，不要编号、不要小标题、不要多余解释；\n"
    "4. 语气克制，面向基层医生的书写习惯。"
)


def render_report_template(visit: dict) -> str:
    """确定性模板：不依赖任何外部服务，保证离线与降级时可复现。"""
    p_cal = float(visit["p_cal"])
    lo = float(visit["lo"])
    hi = float(visit["hi"])
    tier = visit["tier"]
    months = visit.get("interval_months")
    tier_cn = triage_cn(tier)
    spread = hi - lo
    agree = "分歧较小" if spread <= 0.10 else ("分歧中等" if spread <= 0.20 else "分歧较大")

    findings = (
        f"影像所见：患者 T0 / T1 两期肺结节 ROI 经模型比对，"
        f"校准风险值 {p_cal:.2f}（参考区间 {lo:.2f}–{hi:.2f}，18 个视图{agree}）。"
    )
    if tier == "recheck_by_radiologist":
        impression = f"印象：风险分层为{tier_cn}，模型结论不稳定。"
    else:
        impression = f"印象：风险分层为{tier_cn}。"
    if months is None:
        suggestion = "建议：请提交影像科医师人工复核，结合临床与既往史确定随访间隔。"
    else:
        suggestion = f"建议：建议于 {months} 个月后进行下一次低剂量 CT 随访复查。"

    return "\n".join([findings, impression, suggestion, "", DISCLAIMER])


def _report_payload(visit: dict) -> dict:
    """喂给大模型的结构化事实。只有这里的数字允许出现在报告里。"""
    return {
        "patient_id": visit.get("patient_id"),
        "risk": round(float(visit["p_cal"]), 2),
        "ci_low": round(float(visit["lo"]), 2),
        "ci_high": round(float(visit["hi"]), 2),
        "tier": triage_cn(visit["tier"]),
        "interval_months": visit.get("interval_months"),
        "n_views": 18,  # 18 视图 TTA，允许报告里提到这个数
        "raw_reason": visit.get("reason") or "",
    }


def render_report(visit: dict) -> tuple[str, str]:
    """生成报告草稿，返回 (正文, 来源)。来源为 "pangu:<model>" 或 "template"。

    大模型任何一步出问题（未配置 / 超时 / 鉴权失败 / 编造了新数字）都退回模板，
    绝不把一次失败的生成结果当作报告交给医生。

    同一份结构化结论只会生成同一份草稿：配置了 REDIS_URL 时结果写入 Redis(DCS)
    缓存（7 天），重复调用不再重复计费/等待；Redis 不可用则透明退化为直算。
    """
    payload = _report_payload(visit)
    cache_key = "lungcare:report:v1:" + hashlib.sha256(
        json.dumps(
            {"payload": payload, "llm": llm.describe(),
             "prompt": REPORT_SYSTEM_PROMPT, "temp": 0.2},
            ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    hit = cache.get_json(cache_key)
    if isinstance(hit, dict) and isinstance(hit.get("text"), str) and hit["text"]:
        return hit["text"], hit.get("source", "template")

    if not llm.enabled():
        text, source = render_report_template(visit), "template"
        cache.set_json(cache_key, {"text": text, "source": source})
        return text, source

    user_msg = (
        "以下是模型输出的结构化结论（JSON），请据此改写报告：\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    try:
        text = llm.chat(
            [
                {"role": "system", "content": REPORT_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            temperature=0.2,
            max_tokens=600,
        ).strip()
    except llm.LLMError as exc:
        print(f"[report] 盘古调用失败，降级模板：{exc}")
        return render_report_template(visit), "template"

    # 数字审计：报告里不许出现输入里没有的数字
    extra = llm.numbers_not_in(text, llm.allowed_numbers(payload))
    if extra:
        print(f"[report] 盘古输出包含未提供数值 {extra}，已丢弃并降级模板")
        return render_report_template(visit), "template"

    if "影像所见" not in text or "建议" not in text:
        print("[report] 盘古输出缺三段结构，已丢弃并降级模板")
        return render_report_template(visit), "template"

    full = text + "\n\n" + DISCLAIMER
    source = f"pangu:{llm.describe()}"
    cache.set_json(cache_key, {"text": full, "source": source})
    return full, source


# --------------------------------------------------------------------------- #
# FastAPI 应用与路由
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI):
    if INFER_BACKEND not in ("onnx", "stub"):
        raise RuntimeError(f"INFER_BACKEND 只能是 'onnx' 或 'stub'，当前为 {INFER_BACKEND!r}")
    init_db()
    seed_followups()
    yield


app = FastAPI(title="肺影随访 Demo", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ReportRequest(BaseModel):
    patient_id: str


@app.get("/", include_in_schema=False, summary="Demo 页面")
def index():
    """返回前端占位页 web/index.html。"""
    if not WEB_INDEX.exists():
        raise HTTPException(status_code=404, detail="web/index.html 不存在")
    return FileResponse(str(WEB_INDEX))


@app.get("/api/healthz", summary="健康检查：当前推理后端与报告来源", tags=["系统"])
def healthz():
    model = "lung.onnx" if (INFER_BACKEND == "onnx" and MODEL_PATH.exists()) else "none"
    return {"ok": True, "backend": INFER_BACKEND, "model": model,
            "report": llm.describe(), "cache": cache.describe()}


@app.post("/api/predict", summary="上传两张 ROI 图片推理", tags=["推理"])
async def api_predict(
    request: Request,
    file_t0: UploadFile = File(...),
    file_t1: UploadFile = File(...),
    patient_id: str | None = Form(None),
):
    """上传 T0 / T1 两张 ROI 图片，返回校准风险、区间、分层与随访建议。"""
    data_t0 = await file_t0.read()
    data_t1 = await file_t1.read()
    if len(data_t0) > 16 * 1024 * 1024 or len(data_t1) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="单张图片过大（上限 16MB）")

    pid = (patient_id or "").strip()
    if not pid:
        pid = "anon_" + hashlib.md5(data_t0 + data_t1).hexdigest()[:8]

    try:
        if INFER_BACKEND == "stub":
            p_cal, lo, hi, p_views = _stub_predict(data_t0, data_t1, pid)
            model_name, demo = "none", True
        else:
            try:
                patch_t0 = load_patch_from_image(data_t0)
                patch_t1 = load_patch_from_image(data_t1)
            except Exception as exc:  # 图片损坏 / 非图片
                raise HTTPException(status_code=400, detail=f"图片解析失败：{exc}") from exc
            p_cal, lo, hi, p_views = _onnx_predict(patch_t0, patch_t1)
            model_name, demo = "lung.onnx", False
    except ModelUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    months, tier = triage(p_cal, lo, hi)
    reason = reason_text(tier, p_cal, lo, hi)

    save_visit(pid, p_cal, lo, hi, tier, months, reason, p_views, model_name, demo)

    return {
        "patient_id": pid,
        "p_cal": p_cal,
        "lo": lo,
        "hi": hi,
        "tier": tier,
        "interval_months": months,      # 转人工时为 None
        "reason": reason,
        "p_views": p_views,
        "model": model_name,
        "demo": demo,
    }


class CaseRequest(BaseModel):
    case: str                      # 病例名，见 GET /api/cases
    patient_id: str | None = None  # 缺省沿用 manifest 里的 NLST 编号


@app.get("/api/cases", summary="演示病例清单（覆盖五种结局）", tags=["系统"])
def api_cases():
    """演示病例清单。

    病例由 tools/pick_cases.py 离线挑好并导出成 .npz（真实 16 层 ROI），
    覆盖 high / recheck / mid / low / 误报 五种结局，演示时点选即跑，
    不用现场等上传，也不会因为"截图复制成 16 层"而让模型看到退化输入。
    """
    mf = CASES_DIR / "manifest.json"
    if not mf.exists():
        return {"cases": [], "hint": "运行 python tools/pick_cases.py 生成演示病例"}
    items = json.loads(mf.read_text(encoding="utf-8"))
    for it in items:
        it["available"] = (CASES_DIR / f"{it['case']}.npz").exists()
    return {"cases": items, "backend": INFER_BACKEND}


@app.get("/api/case/{case}/slice", summary="病例某一时点某一层的 ROI 切片（PNG）", tags=["系统"])
def api_case_slice(case: str, t: int = 0, z: int = 8, scale: int = 4):
    """病例某一时点、某一层的 64×64 ROI，渲染成放大后的 PNG，供前端做 T0/T1 对照。

    节点 ROI 已经是 [0,1] 的归一化灰度，这里只做整数倍最近邻放大，
    不插值、不锐化，宁可看着"像素块"，也不要让医生以为看到的是原始分辨率影像。
    """
    case = _safe_case(case)
    npz_path = CASES_DIR / f"{case}.npz"
    if not npz_path.exists():
        raise HTTPException(status_code=404, detail=f"病例 {case!r} 不存在")
    if t not in (0, 1) or not (0 <= z < 16) or not (1 <= scale <= 8):
        raise HTTPException(status_code=400, detail="t 取 0/1，z 取 0-15，scale 取 1-8")

    from PIL import Image

    roi = np.load(npz_path)["roi"]                      # (2,16,64,64)
    arr = np.clip(roi[t, z], 0.0, 1.0)
    img = Image.fromarray((arr * 255).astype(np.uint8), mode="L")
    img = img.resize((64 * scale, 64 * scale), Image.NEAREST)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.post("/api/cases/import", summary="导入一个 .npz 病例（(2,16,64,64) ROI）", tags=["系统"])
async def api_case_import(file: UploadFile = File(...),
                          patient_id: str = Form(""),
                          age: str = Form(""),
                          sex: str = Form(""),
                          lesion_mm: float = Form(0.0),
                          overwrite: bool = Form(False),
                          user: dict = Depends(current_user)):
    """从一份 .npz 导入真实 ROI 病例，立刻跑一遍模型并把结果写进 manifest。

    这是「自己导入数据」的完整形态：上传的 (2,16,64,64) 就是模型实际的输入，
    不是截图，导入后该病例会出现在左侧列表里，可以走完全部推理/报告/随访流程。
    """
    raw = await file.read()
    if len(raw) > 64 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件过大（上限 64MB）")
    try:
        with np.load(io.BytesIO(raw)) as z:
            if "roi" not in z:
                raise HTTPException(status_code=400, detail="npz 里缺少 roi 数组")
            roi = z["roi"].astype(np.float32)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"读不出 npz：{exc}")
    if roi.shape != (2, 16, 64, 64):
        raise HTTPException(status_code=400,
                            detail=f"roi 形状应为 (2,16,64,64)，收到 {tuple(roi.shape)}")
    if not np.isfinite(roi).all():
        raise HTTPException(status_code=400, detail="roi 里有 NaN / Inf")
    roi = np.clip(roi, 0.0, 1.0)

    pid = patient_id.strip() or ("U" + datetime.now(timezone.utc).strftime("%m%d%H%M%S"))
    case_id = "u_" + "".join(ch for ch in pid if ch.isalnum() or ch in "-_").lower()[:40]
    mf = CASES_DIR / "manifest.json"
    items = _all_cases()
    existing = next((it for it in items if it.get("case") == case_id), None)
    if existing is not None:
        if existing.get("source") != "upload":
            raise HTTPException(status_code=409,
                                detail=f"病例 {case_id!r} 是内置演示病例，不能覆盖；换个 patient_id")
        if not overwrite:
            raise HTTPException(status_code=409,
                                detail=f"病例 {case_id!r} 已存在；勾选「覆盖同编号」或换个 patient_id")
    try:
        if INFER_BACKEND == "stub":
            p_cal, lo, hi, p_views = _stub_predict(
                case_id.encode("utf-8"), b"\x1fcase", pid)
            model_name = "none"
        else:
            if not MODEL_PATH.exists():
                raise ModelUnavailable(
                    f"未找到模型文件 {MODEL_PATH.name}，请导出 model/lung.onnx，"
                    f"或设置 INFER_BACKEND=stub。")
            p_cal, lo, hi, p_views = _onnx_predict(roi[0], roi[1])
            model_name = "lung.onnx"
    except ModelUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    months, tier = triage(p_cal, lo, hi)
    meta = {
        "case": case_id, "pid": pid, "patient_id": pid, "label": None, "fold": 0,
        "p_cal": p_cal, "lo": lo, "hi": hi, "tier": tier, "months": months,
        "reason": reason_text(tier, p_cal, lo, hi),
        "age": age.strip() or None, "sex": sex.strip() or None,
        "lesion_mm": float(lesion_mm) or None,
        "days_t0": None, "days_t1": None, "interval_days": None,
        "n_screens": 1, "source": "upload",
    }
    np.savez_compressed(CASES_DIR / f"{case_id}.npz", roi=roi)
    if existing is not None:
        # 覆盖：保留原条目位置，替换为新的元信息；清掉旧径线，避免同一病例两份随访记录
        items[items.index(existing)] = meta
        with get_conn() as c:
            c.execute("DELETE FROM nodule_followups WHERE case_id = ?", (case_id,))
    else:
        items.append(meta)
    mf.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    add_followup(case_id, datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                 float(lesion_mm) or 5.0, "导入", source="import")
    audit("import_case", pid,
          f"{'覆盖' if existing is not None else '导入'} tier={tier} p_cal={p_cal:.3f} 病例={case_id}",
          actor=_actor(user))
    return {"case": case_id, "patient_id": pid, "p_cal": p_cal, "lo": lo,
            "hi": hi, "tier": tier, "interval_months": months,
            "reason": meta["reason"], "p_views": p_views, "model": model_name,
            "meta": meta, "overwritten": existing is not None}


@app.post("/api/predict_case", summary="按病例名推理（输入真数据，非截图）", tags=["推理"])
def api_predict_case(req: CaseRequest, user: dict = Depends(current_user)):
    """按病例名推理。走的是真数据（(2,16,64,64)），比上传截图那条路更接近真实场景。"""
    case = _safe_case(req.case)
    npz_path = CASES_DIR / f"{case}.npz"
    mf = CASES_DIR / "manifest.json"
    if not npz_path.exists() or not mf.exists():
        raise HTTPException(status_code=404, detail=f"病例 {case!r} 不存在")

    meta = next((it for it in json.loads(mf.read_text(encoding="utf-8"))
                 if it.get("case") == case), None)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"manifest 里没有 {case!r}")

    pid = (req.patient_id or meta.get("patient_id") or f"NLST-{meta['pid']}").strip()
    roi = np.load(npz_path)["roi"].astype(np.float32)          # (2,16,64,64)

    # 同一个输入张量+同一个模型文件 → 结果确定，可缓存到 Redis(DCS)；未配 REDIS_URL 则直算
    model_key = (
        f"{MODEL_PATH.name}:{MODEL_PATH.stat().st_size}:{MODEL_PATH.stat().st_mtime_ns}"
        if MODEL_PATH.exists() else "none"
    )
    cache_key = "lungcare:pred:v1:" + hashlib.sha256(
        f"{INFER_BACKEND}|{model_key}|".encode() + roi.tobytes()
    ).hexdigest()
    cached = cache.get_json(cache_key)
    if (isinstance(cached, dict) and "p_cal" in cached and "p_views" in cached):
        p_cal, lo, hi, p_views = cached["p_cal"], cached["lo"], cached["hi"], cached["p_views"]
        model_name, demo = cached.get("model", "lung.onnx"), bool(cached.get("demo", False))
    else:
        try:
            if INFER_BACKEND == "stub":
                p_cal, lo, hi, p_views = _stub_predict(
                    case.encode("utf-8"), b"\x1fcase", pid)
                model_name, demo = "none", True
            else:
                if not MODEL_PATH.exists():
                    raise ModelUnavailable(
                        f"未找到模型文件 {MODEL_PATH.name}，"
                        f"请导出 model/lung.onnx，或设置 INFER_BACKEND=stub。")
                p_cal, lo, hi, p_views = _onnx_predict(roi[0], roi[1])
                model_name, demo = "lung.onnx", False
        except ModelUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        cache.set_json(cache_key, {"p_cal": p_cal, "lo": lo, "hi": hi,
                                   "p_views": p_views, "model": model_name,
                                   "demo": demo})

    months, tier = triage(p_cal, lo, hi)
    reason = reason_text(tier, p_cal, lo, hi)
    save_visit(pid, p_cal, lo, hi, tier, months, reason, p_views, model_name, demo)
    audit("predict", pid, f"p_cal={p_cal:.3f} tier={tier} 病例={case}", actor=_actor(user))

    return {
        "patient_id": pid,
        "case": case,
        "p_cal": p_cal,
        "lo": lo,
        "hi": hi,
        "tier": tier,
        "interval_months": months,
        "reason": reason,
        "p_views": p_views,
        "model": model_name,
        "demo": demo,
        # 只给答辩/自查用：真实标签，前端不要展示（否则现场演示就成了开卷考试）
        "_label": meta.get("label"),
    }


@app.delete("/api/cases/{case}", summary="删除已导入的病例（内置演示病例不可删）", tags=["系统"])
def api_case_delete(case: str, user: dict = Depends(current_user)):
    """删除通过 /api/cases/import 导入的病例：npz 文件、manifest 条目与关联记录。

    内置的 5 个演示病例（source != "upload"）永远不可删，避免演示现场被一键清空。
    仅删除本病例自己的径线与该患者的随访/报告；审计日志保留（审计只追加不删除）。
    """
    case = _safe_case(case)
    mf = CASES_DIR / "manifest.json"
    items = _all_cases()
    hit = next((it for it in items if it.get("case") == case), None)
    if hit is None:
        raise HTTPException(status_code=404, detail=f"病例 {case!r} 不存在")
    if hit.get("source") != "upload":
        raise HTTPException(status_code=403, detail="内置演示病例不可删除")
    pid = hit.get("patient_id") or hit.get("pid") or case
    items.remove(hit)
    mf.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    npz_path = CASES_DIR / f"{case}.npz"
    if npz_path.exists():
        npz_path.unlink()
    ensure_import_table()
    with get_conn() as c:
        c.execute("DELETE FROM nodule_followups WHERE case_id = ?", (case,))
        c.execute("DELETE FROM visits WHERE patient_id = ?", (pid,))
        c.execute("DELETE FROM reports WHERE patient_id = ?", (pid,))
        c.execute("DELETE FROM imported_cases WHERE case_id = ?", (case,))
    audit("delete_case", pid, f"病例={case}", actor=_actor(user))
    return {"deleted": case, "patient_id": pid}


@app.post("/api/report", summary="生成三段式报告草稿（版本自增）", tags=["推理"])
def api_report(req: ReportRequest, user: dict = Depends(current_user)):
    """根据患者最近一条随访记录生成报告草稿并落库（version 按患者自增）。"""
    visit = latest_visit(req.patient_id)
    if visit is None:
        raise HTTPException(status_code=404, detail=f"未找到患者 {req.patient_id} 的随访记录")
    text, source = render_report(visit)
    version = next_report_version(req.patient_id)
    save_report(req.patient_id, version, text, visit["demo"])
    audit("report", req.patient_id, f"v{version} 来源={source}", actor=_actor(user))
    return {"report_text": text, "version": version, "demo": visit["demo"], "source": source}


@app.get("/api/followup/{patient_id}", summary="患者历次随访记录（倒序）", tags=["随访"])
def api_followup(patient_id: str):
    """返回该患者历次随访记录（倒序）。"""
    return list_visits(patient_id)


@app.get("/api/stats", summary="各分层例数与平均风险值", tags=["随访"])
def api_stats():
    """演示用统计：总例数、各分层例数、平均风险值。"""
    return compute_stats()

# --------------------------------------------------------------------------- #
# 纵向随访：径线记录 -> VDT -> 状态机 -> 复查计划（功能 ④⑤）
# --------------------------------------------------------------------------- #
FOLLOWUP_SEED = CASES_DIR / "followups.json"


def _case_meta(case_id: str) -> dict:
    mf = CASES_DIR / "manifest.json"
    if not mf.exists():
        return {}
    try:
        items = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    hit = next((it for it in items if it.get("case") == case_id), None)
    if hit:
        return hit
    return next((it for it in _imported_cases() if it.get("case") == case_id), {})


def list_followups(case_id: str) -> list:
    """按检查日期升序返回该结节的径线记录。"""
    with get_conn() as c:
        rows = c.execute(
            "SELECT exam_date, diameter_mm, reader, source FROM nodule_followups"
            " WHERE case_id = ? ORDER BY exam_date ASC", (case_id,)).fetchall()
    return [{"exam_date": r[0], "diameter_mm": r[1], "reader": r[2], "source": r[3]}
            for r in rows]


def add_followup(case_id: str, exam_date: str, diameter_mm: float,
                 reader: str = "医生", source: str = "doctor") -> None:
    with get_conn() as c:
        c.execute(
            "INSERT INTO nodule_followups (case_id, exam_date, diameter_mm, reader,"
            " source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, exam_date, float(diameter_mm), reader[:32], source[:16], _now()))


def seed_followups() -> None:
    """首次启动时灌入演示径线。已有任何记录就不再动，避免覆盖医生录入。"""
    if not FOLLOWUP_SEED.exists():
        return
    with get_conn() as c:
        n = c.execute("SELECT COUNT(*) FROM nodule_followups").fetchone()[0]
    if n:
        return
    try:
        doc = json.loads(FOLLOWUP_SEED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for case_id, recs in (doc.get("records") or {}).items():
        for r in recs:
            add_followup(case_id, r["exam_date"], r["diameter_mm"],
                         r.get("reader", "演示"), doc.get("source", "demo"))


def _plan_months(case_id: str) -> int:
    """复查间隔取该病例最近一次模型判读的建议；没有判读过就用中间地带默认值。"""
    meta = _case_meta(case_id)
    pid = meta.get("patient_id") or (f"NLST-{meta['pid']}" if meta.get("pid") else case_id)
    visit = latest_visit(pid)
    if visit and visit.get("interval_months"):
        return int(visit["interval_months"])
    return 6


def nodule_view(case_id: str) -> dict:
    """把「记录 + 判读 + 计划」拼成一个前端可直接渲染的对象。"""
    if not _valid_case(case_id):
        raise HTTPException(status_code=404, detail=f"病例 {case_id!r} 不存在")
    recs = list_followups(case_id)
    plan = _plan_months(case_id)
    summary = clinical.summarize(recs, plan_months=plan)
    return {
        "case": case_id,
        "records": recs,
        "plan_months": plan,
        "summary": summary,
        "narrative": clinical.narrate(summary),
        "seed_source": "demo" if any(r.get("source") == "demo" for r in recs) else "doctor",
    }


def _all_cases() -> list:
    mf = CASES_DIR / "manifest.json"
    if not mf.exists():
        return []
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _pid_of(meta: dict, case_id: str) -> str:
    """患者编号：导入病例自带 patient_id，内置病例用 NLST-{pid} 拼出来。"""
    if meta.get("patient_id"):
        return str(meta["patient_id"])
    if meta.get("pid") is not None:
        return f"NLST-{meta['pid']}"
    return case_id


def ensure_import_table() -> None:
    """导入的患者（没有影像病例、只有径线）单独一张表，不动 manifest。"""
    ddl = (
        """CREATE TABLE IF NOT EXISTS imported_cases (
               case_id    VARCHAR(64) PRIMARY KEY,
               patient_id VARCHAR(64) NOT NULL,
               age        VARCHAR(16),
               sex        VARCHAR(8),
               lesion_mm  DOUBLE,
               created_at VARCHAR(32) NOT NULL
           )"""
        if _db_kind() == "mysql"
        else """CREATE TABLE IF NOT EXISTS imported_cases (
               case_id    TEXT PRIMARY KEY,
               patient_id TEXT NOT NULL,
               age        TEXT,
               sex        TEXT,
               lesion_mm  REAL,
               created_at TEXT NOT NULL
           )"""
    )
    with get_conn() as c:
        c.execute(ddl)


def _imported_cases() -> list:
    try:
        ensure_import_table()
        with get_conn() as c:
            rows = c.execute(
                "SELECT case_id, patient_id, age, sex, lesion_mm, created_at"
                " FROM imported_cases ORDER BY created_at ASC").fetchall()
    except Exception:  # noqa: BLE001  表还没建好时当期队列就当没有导入病例
        return []
    return [{"case": r[0], "patient_id": r[1], "age": r[2], "sex": r[3],
             "lesion_mm": r[4], "created_at": r[5]} for r in rows]


def _find_case_by_pid(patient_id: str) -> dict | None:
    """把 CSV 里的 patient_id（NLST-105742 / 105742 / 自建编号）映射到病例。"""
    pid = (patient_id or "").strip()
    digits = pid.replace("NLST-", "").strip()
    for meta in _all_cases():
        if str(meta.get("pid")) == digits:
            return meta
    for meta in _imported_cases():
        if meta.get("patient_id") == pid:
            return meta
    return None


def _valid_case(case_id: str) -> bool:
    return (case_id in {it.get("case") for it in _all_cases()}
            or case_id in {it.get("case") for it in _imported_cases()})


class FollowupRequest(BaseModel):
    exam_date: str
    diameter_mm: float
    reader: str = "医生"


@app.get("/api/nodule/{case_id}", summary="纵向随访：VDT、六态状态、复查计划", tags=["随访"])
def api_nodule(case_id: str):
    """该结节的历次径线 + VDT / 状态机判读结果。"""
    return nodule_view(case_id)


@app.get("/api/cohort", summary="队列看板：全部病例的状态、逾期与风险一屏汇总", tags=["随访"])
def api_cohort():
    """把「一个病人」的视角扩成「一个科室的台账」。

    随访护士每天要做的事不是读一个病例，而是翻完名单找出「这个月谁该复查、
    谁已经逾期、谁跟丢了」。这个接口把每个病例的模型风险、VDT 状态、计划复查日
    和逾期天数压成一行，前端直接渲染成表，按「逾期 → 风险」排序。
    """
    items = []
    for meta in list(_all_cases()) + list(_imported_cases()):
        case_id = meta.get("case")
        if not case_id:
            continue
        row = {
            "case": case_id,
            "pid": meta.get("pid"),
            "patient_id": meta.get("patient_id") or f"NLST-{meta.get('pid')}",
            "age": meta.get("age"),
            "sex": meta.get("sex"),
            "lesion_mm": meta.get("lesion_mm"),
            "label": meta.get("label"),
            "p_cal": meta.get("p_cal"),
            "tier": meta.get("tier"),
            "months": meta.get("months"),
            "state": None, "state_cn": None,
            "vdt_days": None, "next_exam": None, "overdue_days": 0,
            "n_records": 0,
        }
        try:
            view = nodule_view(case_id)
            s = view["summary"]
            row.update({
                "state": s.get("state"), "state_cn": s.get("state_cn"),
                "vdt_days": s.get("vdt_days"), "next_exam": s.get("next_exam"),
                "overdue_days": s.get("overdue_days") or 0,
                "n_records": s.get("n_records") or 0,
            })
        except HTTPException:
            pass
        except Exception:  # noqa: BLE001  单个病例算坏了不能拖垮整张表
            row["state_cn"] = "判读异常"
        items.append(row)

    items.sort(key=lambda r: (-(r.get("overdue_days") or 0), -(r.get("p_cal") or 0)))
    states = ("growing", "indeterminate", "stable", "shrinking", "lost", "new")
    counts = {
        "total": len(items),
        "overdue": sum(1 for r in items if (r.get("overdue_days") or 0) > 0),
        "high": sum(1 for r in items if r.get("tier") == "high"),
    }
    for st in states:
        counts[st] = sum(1 for r in items if r.get("state") == st)
    return {"items": items, "counts": counts,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


@app.post("/api/demo/reset", summary="重置演示数据（清空记录并重新灌入演示径线）", tags=["系统"])
def api_demo_reset(user: dict = Depends(current_user)):
    """把演示数据恢复到「刚装好」的状态，方便录屏/答辩时反复重来。

    只清数据库里的运行时数据，不动病例影像与 manifest；重置后重新灌入演示径线。
    上传/导入的 npz 病例文件保留（它们在 manifest 里，不属于演示数据）。
    """
    tables = ("audit_log", "reports", "nodule_followups", "visits", "imported_cases")
    with get_conn() as c:
        for tb in tables:
            try:
                c.execute("DELETE FROM " + tb)
            except Exception:  # 表还没建过就跳过
                pass
        try:
            for tb in tables:
                c.execute("DELETE FROM sqlite_sequence WHERE name=?", (tb,))
        except Exception:  # MySQL 没有 sqlite_sequence
            pass
    seed_followups()
    counts = {}
    with get_conn() as c:
        for tb in tables:
            try:
                counts[tb] = c.execute("SELECT COUNT(*) FROM " + tb).fetchone()[0]
            except Exception:
                counts[tb] = 0
    return {"ok": True, "counts": counts}


@app.post("/api/cohort/import", summary="批量导入随访径线 CSV（患者编号 + 日期 + 径线）", tags=["随访"])
async def api_cohort_import(file: UploadFile = File(...), user: dict = Depends(current_user)):
    """导入一份 CSV：`patient_id, exam_date, diameter_mm, reader`。

    已存在的患者（NLST 病例或之前导入的）把记录追加到它的随访里；
    新编号会自动建一个「只测径线、没有影像」的导入病例。
    每行独立校验，坏行跳过并原样报回来，不会半途废掉整批。
    """
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV 为空或缺少表头")
    need = {"patient_id", "exam_date", "diameter_mm"}
    missing = need - {f.strip() for f in reader.fieldnames}
    if missing:
        raise HTTPException(status_code=400,
                            detail=f"缺少列：{', '.join(sorted(missing))}（表头应为 patient_id,exam_date,diameter_mm,reader）")

    imported, errors, patients = 0, [], set()
    for idx, row in enumerate(reader, start=2):
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        pid = row.get("patient_id", "")
        date = row.get("exam_date", "")
        try:
            mm = float(row.get("diameter_mm", ""))
        except ValueError:
            mm = None
        if not pid or not date or mm is None or not (0 < mm < 200):
            errors.append({"line": idx, "reason": "字段缺失或数值不合法"})
            continue
        try:
            date = clinical.parse_date(date).isoformat()
        except ValueError:
            errors.append({"line": idx, "reason": "exam_date 需为 YYYY-MM-DD"})
            continue
        meta = _find_case_by_pid(pid)
        if meta is None:
            case_id = "m_" + "".join(ch for ch in pid if ch.isalnum() or ch in "-_").lower()[:40]
            ensure_import_table()
            with get_conn() as c:
                c.execute(
                    "INSERT INTO imported_cases (case_id, patient_id, age, sex, lesion_mm, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (case_id, pid, None, None, mm, _now()))
            meta = {"case": case_id, "patient_id": pid}
        case_id = meta["case"]
        add_followup(case_id, date, mm, row.get("reader") or "导入", source="import")
        patients.add(pid)
        imported += 1

    if imported:
        audit("import", f"{len(patients)} 名患者", f"{imported} 行径线（CSV）", actor=_actor(user))
    return {"imported": imported, "patients": len(patients), "errors": errors}


@app.get("/api/cohort/import.csv", summary="下载批量导入的 CSV 模板", tags=["随访"])
def api_cohort_template():
    rows = [["patient_id", "exam_date", "diameter_mm", "reader"],
            ["NLST-105742", "2025-06-15", "12.0", "张医生"],
            ["CLN-0001", "2026-01-10", "6.5", "李医生"]]
    body = _csv(rows)
    return Response(content=body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="cohort_import_template.csv"'})


@app.post("/api/nodule/{case_id}/followups", summary="补录一次径线测量", tags=["随访"])
def api_add_followup(case_id: str, req: FollowupRequest, user: dict = Depends(current_user)):
    """补录一次径线测量，随后返回最新的判读结果。"""
    case_id = _safe_case(case_id)
    if not _valid_case(case_id):
        raise HTTPException(status_code=404, detail=f"病例 {case_id!r} 不存在")
    try:
        exam_date = clinical.parse_date(req.exam_date).isoformat()
    except ValueError:
        raise HTTPException(status_code=422, detail="exam_date 需为 YYYY-MM-DD")
    if not (1.0 <= req.diameter_mm <= 120.0):
        raise HTTPException(status_code=422, detail="diameter_mm 需在 1~120 mm 之间")
    add_followup(case_id, exam_date, req.diameter_mm, req.reader or "医生")
    audit("followup", case_id, f"{exam_date} {req.diameter_mm}mm by {req.reader or '医生'}",
          actor=_actor(user))
    return nodule_view(case_id)

# --------------------------------------------------------------------------- #
# 审计日志与 CSV 导出（功能：可追溯 / 可实际应用）
# --------------------------------------------------------------------------- #
def audit(action: str, subject: str, detail: str = "", actor: str = "演示医生") -> None:
    """记一条审计。写失败绝不影响主流程，审计是旁路，不是依赖。"""
    try:
        with get_conn() as c:
            c.execute(
                "INSERT INTO audit_log (ts, actor, action, subject, detail)"
                " VALUES (?, ?, ?, ?, ?)",
                (_now(), actor[:32], action[:32], subject[:64], detail[:400]))
    except Exception:  # noqa: BLE001 ， 审计失败不该让医生看不到结论
        pass


def _actor(user: dict | None) -> str:
    return (user or {}).get("username") or "演示医生"


def list_audit(limit: int = 50, action: str = "", patient: str = "") -> list:
    """最近的审计记录，支持按动作、按患者/病例 ID（模糊匹配）筛选。"""
    limit = max(1, min(int(limit), 200))
    sql = "SELECT ts, actor, action, subject, detail FROM audit_log"
    cond, args = [], []
    if action:
        cond.append("action = ?")
        args.append(action)
    if patient:
        cond.append("(subject LIKE ? OR detail LIKE ?)")
        like = "%" + patient.strip() + "%"
        args += [like, like]
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with get_conn() as c:
        rows = c.execute(sql, tuple(args)).fetchall()
    return [{"ts": r[0], "actor": r[1], "action": r[2], "subject": r[3], "detail": r[4]}
            for r in rows]


def _csv_escape(v) -> str:
    s = "" if v is None else str(v)
    if any(ch in s for ch in ',"\n\r'):
        s = '"' + s.replace('"', '""') + '"'
    return s


def _csv(rows: list) -> str:
    return "\n".join(",".join(_csv_escape(v) for v in row) for row in rows) + "\n"


@app.get("/api/audit", summary="审计日志（支持按操作/患者筛选）", tags=["安全"])
def api_audit(limit: int = 50, action: str = "", patient: str = "",
              user: dict = Depends(current_user)):
    """最近的审计记录（谁、什么时候、对哪个病例做了什么），可按动作与患者筛选。"""
    with get_conn() as c:
        rows = c.execute("SELECT DISTINCT action FROM audit_log ORDER BY action").fetchall()
    return {"items": list_audit(limit, action=action, patient=patient),
            "actions": [r[0] for r in rows if r and r[0]]}


@app.get("/api/nodules/export.csv", summary="导出 CSV（summary 汇总 / records 逐次）", tags=["随访"])
def api_export_csv(kind: str = "summary", user: dict = Depends(current_user)):
    """导出 CSV：kind=summary 出一行一个结节的汇总；kind=records 出逐次径线。"""
    meta = {it.get("case"): it for it in _all_cases() if it.get("case")}
    for it in _imported_cases():
        if it.get("case"):
            meta.setdefault(it["case"], it)
    cases = list(meta)
    view = [nodule_view(c) for c in cases]

    if kind == "records":
        rows = [["病例", "患者ID", "检查日期", "结节直径mm", "较上次mm", "录入", "数据来源"]]
        for v in view:
            m = meta.get(v["case"], {})
            prev = None
            for r in v["records"]:
                dm = "" if prev is None else round(r["diameter_mm"] - prev, 1)
                rows.append([v["case"], _pid_of(m, v["case"]), r["exam_date"],
                             r["diameter_mm"], dm, r.get("reader", ""), r.get("source", "")])
                prev = r["diameter_mm"]
        fname = "nodule_records.csv"
    else:
        rows = [["病例", "患者ID", "年龄", "性别", "记录数", "最近直径mm",
                 "VDT天", "年增长mm", "生长判读", "状态", "计划复查日", "逾期天数", "判读说明"]]
        for v in view:
            m = meta.get(v["case"], {})
            s = v["summary"]
            rows.append([v["case"], _pid_of(m, v["case"]), m.get("age"), m.get("sex"),
                         s["n_records"], s["d1"], s["vdt_days"], s["rate_mm_year"],
                         s["growth_cn"], s["state_cn"], s["next_exam"], s["overdue_days"],
                         v["narrative"]])
        fname = "nodule_summary.csv"

    audit("export_csv", kind, f"{len(rows) - 1} 行", actor=_actor(user))
    return Response(
        content=_csv(rows).encode("utf-8-sig"),      # 带 BOM，Excel 打开不乱码
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

# ── 登录 ────────────────────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/login", summary="登录换取 JWT", tags=["安全"])
def api_login(req: LoginRequest):
    """换一张 JWT。仅当 AUTH_ENABLED=1 时其它写接口才校验它。"""
    ensure_users()
    u = get_user(req.username.strip())
    if not u or not auth.verify_password(req.password, u["pass_hash"]):
        audit("login_failed", req.username, "密码错误或用户不存在")
        raise HTTPException(401, "用户名或密码错误")
    token = auth.issue_token(u["username"], u["role"])
    audit("login", u["username"], f"role={u['role']}", actor=u["username"])
    return {"token": token, "token_type": "bearer", "username": u["username"],
            "role": u["role"], "expires_in": auth.DEFAULT_TTL,
            "auth_enabled": auth.auth_enabled()}


@app.get("/api/me", summary="当前身份与角色", tags=["安全"])
def api_me(user: dict = Depends(current_user)):
    """当前身份，前端用它决定要不要显示"审计"入口。"""
    return {"username": user["username"], "role": user["role"],
            "auth_enabled": auth.auth_enabled()}
