"""给 FastAPI 路由补上中文 summary 与 tags。

原因：不补的话 /docs 里每个接口都显示 `Api Predict Case` 这种自动生成的名字，
评委点开 Swagger 会一脸问号。补完后 /docs 就是一份可直接演示的接口目录。
"""

from __future__ import annotations

import io
import re

PATH = "api/main.py"

META = {
    ("get", "/api/healthz"): ("健康检查：当前推理后端与报告来源", "系统"),
    ("post", "/api/predict"): ("上传两张 ROI 图片推理", "推理"),
    ("get", "/api/cases"): ("演示病例清单（覆盖五种结局）", "系统"),
    ("get", "/api/case/{case}/slice"): ("病例某一时点某一层的 ROI 切片（PNG）", "系统"),
    ("post", "/api/predict_case"): ("按病例名推理（输入真数据，非截图）", "推理"),
    ("post", "/api/report"): ("生成三段式报告草稿（版本自增）", "推理"),
    ("get", "/api/followup/{patient_id}"): ("患者历次随访记录（倒序）", "随访"),
    ("get", "/api/stats"): ("各分层例数与平均风险值", "随访"),
    ("get", "/api/nodule/{case_id}"): ("纵向随访：VDT、六态状态、复查计划", "随访"),
    ("post", "/api/nodule/{case_id}/followups"): ("补录一次径线测量", "随访"),
    ("get", "/api/audit"): ("审计日志（谁、何时、对哪个病例做了什么）", "安全"),
    ("get", "/api/nodules/export.csv"): ("导出 CSV（summary 汇总 / records 逐次）", "随访"),
    ("post", "/api/login"): ("登录换取 JWT", "安全"),
    ("get", "/api/me"): ("当前身份与角色", "安全"),
}


def main() -> int:
    with io.open(PATH, encoding="utf-8") as f:
        src = f.read()

    changed = 0
    for (method, path), (summary, tag) in META.items():
        # 匹配 @app.get("/api/xxx") 或带已有参数的写法
        pat = re.compile(
            r'@app\.' + method + r'\("' + re.escape(path) + r'"((?:, [^)]*)?)\)'
        )

        def sub(m):
            nonlocal changed
            extra = m.group(1) or ""
            if "summary=" in extra:
                return m.group(0)
            changed += 1
            return (f'@app.{method}("{path}"{extra}, summary="{summary}", '
                    f'tags=["{tag}"])')

        src = pat.sub(sub, src, count=1)

    # 根路径不进 schema，但也补个 tag 便于阅读
    src = src.replace('@app.get("/", include_in_schema=False)',
                      '@app.get("/", include_in_schema=False, summary="Demo 页面")', 1)

    with io.open(PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(src)
    print(f"已补 {changed} 个接口的 summary/tags")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
