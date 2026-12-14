# -*- coding: utf-8 -*-
"""把 docx 中与当前实现不一致的表述改为如实口径（幂等）。"""
from pathlib import Path

from docx import Document

DOCX = Path(__file__).resolve().parents[2] / "交付" / "【赛题1-模板1】初赛-杭州电子科技大学-EWBOOM-林祺铭.docx"

REPL = [
    (
        "· 运行：ECS 云主机（Docker 容器承载 FastAPI 推理服务，安全组仅放行 8080）",
        "· 运行：ECS 云主机（systemd 托管 FastAPI 服务，安全组放行 8098；附 Dockerfile 可容器化复现）",
    ),
    (
        "· 数据：RDS for MySQL（患者主索引、随访档案、报告版本、审计日志）+ Redis（推理结果缓存、上传幂等键）+ "
        "OBS（原始影像、热力图、报告 PDF 制品）（竞赛演示环境以本地 sqlite / 本地盘落库，填 DATABASE_URL 即切 RDS；Redis 与 OBS 为预留接入点）",
        "· 数据：RDS for MySQL 8.4（已接入：患者主索引、随访档案、报告版本、审计日志、用户）+ Redis / OBS（预留接入点；当前以进程内缓存与 ECS 本地磁盘替代；本地演示可用 sqlite，填 DATABASE_URL 即切）",
    ),
    (
        "· 生成：盘古大模型（Maas）将结构化结果渲染为结构化报告草稿",
        "· 生成：盘古大模型（Maas）预留接入，用于渲染三段式报告草稿；未部署时自动降级为确定性模板",
    ),
    (
        "（5）部署上线。 ECS、RDS、Redis、OBS 通过智能体关联的 Skills 开通与配置，安全组、连接串、环境变量一次性写进配置，避免「手动点控制台、参数对不上」的老问题。",
        "（5）部署上线。 ECS 与 RDS 经控制台与智能体辅助开通并配置——安全组、连接串、环境变量写进配置；Redis、OBS 作为预留接入点。",
    ),
    (
        "系统分四层：使用端（浏览器）、应用与智能层（ECS 上的 FastAPI 推理服务 + 三模块智能核心 + 盘古 Maas）、数据层（RDS / Redis / OBS）、研发层（CodeArts 代码智能体）。医生上传两张结节 ROI 后，推理服务在 CPU 上完成 18 个视图（3 尺度 × 2 时点 × 3 相邻切片）的前向计算，输出校准概率与随访间隔，再由盘古把结构化 JSON 渲染成报告草稿，全过程写入 RDS 审计，制品存入 OBS。",
        "系统分四层：使用端（浏览器）、应用与智能层（ECS 上的 FastAPI 推理服务 + 三模块智能核心 + 盘古 MaaS 接入点）、数据层（RDS for MySQL 已接入；Redis / OBS 预留）、研发层（CodeArts 代码智能体）。医生上传两张结节 ROI 后，推理服务在 CPU 上完成 18 个视图（3 尺度 × 2 时点 × 3 相邻切片）的前向计算，输出校准概率与随访间隔，再由报告渲染生成草稿（盘古未部署时降级确定性模板），全过程写入 RDS 审计，制品存 ECS 本地磁盘（OBS 预留）。",
    ),
    (
        "报告落库到 RDS 并带版本号，医生修改的每一版都留痕，满足可追溯要求。Redis 缓存同一份输入的渲染结果，重复调用不重复计费。（未配置盘古 Maas 时自动降级为确定性模板，接口与字段不变，报告来源字段会标明）",
        "报告落库到 RDS 并带版本号，医生修改的每一版都留痕，满足可追溯要求。（盘古 Maas 当前为预留接入点；未配置时自动降级为确定性模板，接口与字段不变，报告来源字段会标明）",
    ),
    (
        "（5）部署上线。 ECS 与 RDS 经控制台与智能体辅助开通并配置——安全组、连接串、环境变量写进配置；Redis、OBS 作为预留接入点。",
        "（5）部署上线。 ECS 与 RDS 经云控制台开通并配置——安全组、连接串、环境变量写进配置；Redis、OBS 作为预留接入点。",
    ),
    (
        "· 生成：盘古大模型（Maas）预留接入，用于渲染三段式报告草稿；未部署时自动降级为确定性模板",
        "· 生成：盘古大模型（MaaS）预留接入，用于渲染三段式报告草稿；未部署时自动降级为确定性模板",
    ),
    (
        "开发者平台：ModelArts Studio 当前未部署盘古大模型。",
        "开发者平台：ModelArts Studio 当前未部署盘古大模型。",
    ),
    (
        "· 关键截图：CodeArts 对话与生成记录、ECS 部署成功页面、RDS/Redis/OBS 实例、Demo 页面运行截图",
        "· 关键截图：CodeArts 对话与生成记录、ECS 部署成功页面、RDS 实例、Demo 页面运行截图",
    ),
]


def replace_in_par(par, old, new):
    if old not in par.text:
        return 0
    if len(par.runs) == 1:
        par.runs[0].text = par.text.replace(old, new)
        return 1
    # 跨 run：整段文本写回第一个 run，保留第一 run 格式
    txt = par.text.replace(old, new)
    par.runs[0].text = txt
    for r in par.runs[1:]:
        r.text = ""
    return 1


def main():
    doc = Document(str(DOCX))
    seen, n = set(), 0
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                key = cell._tc.getroottree().getpath(cell._tc)
                if key in seen:
                    continue
                seen.add(key)
                for par in cell.paragraphs:
                    for old, new in REPL:
                        if replace_in_par(par, old, new):
                            n += 1
                            print("replaced:", old[:28])
    doc.save(str(DOCX))
    print("total replaced:", n)


if __name__ == "__main__":
    main()
