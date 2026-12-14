"""把演示数据恢复到「刚装好」的状态。

为什么需要：录视频一定会拍多遍，每遍都会写进 visits / reports / audit_log
和新增径线；第二遍开始时页面上的记录数、VDT、随访时间轴都跟第一遍不一样，
观众会看得出剪辑痕迹，评委也可能觉得数据是现编的。

用法（服务运行中直接跑即可，脚本只写库、不碰进程）：
    python tools/reset_demo.py

它会做三件事：
    1. 清空 visits / reports / audit_log / nodule_followups
    2. 用 data/cases/followups.json 重新灌入演示径线
    3. 打印各表行数，确认回到基线（visits 6 / followups 12 / reports 0）
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import main as M  # noqa: E402

# 顺序有讲究：先删依赖别人的表，再删被依赖的
TABLES = ("audit_log", "reports", "nodule_followups", "visits", "imported_cases")


def main() -> int:
    with M.get_conn() as c:
        try:
            c.execute("DELETE FROM imported_cases")
        except Exception:  # 表还没被建过（没有导入过 CSV）
            pass
        for t in TABLES:
            try:
                c.execute("DELETE FROM " + t)
            except Exception:
                pass
        for t in TABLES:
            try:
                c.execute("DELETE FROM sqlite_sequence WHERE name=?", (t,))
            except Exception:  # 表没自增列时忽略
                pass

    M.seed_followups()

    with M.get_conn() as c:
        rows = {}
        for t in TABLES:
            try:
                rows[t] = c.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
            except Exception:
                rows[t] = 0
    print("已重置：", "  ".join(f"{k}={v}" for k, v in rows.items()))
    if rows["nodule_followups"] == 0:
        print("提示：followups 为 0，检查 data/cases/followups.json 是否存在")
    print("现在可以开始录像；每拍一遍之前重跑一次本脚本。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
