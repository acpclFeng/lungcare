# 肺影随访 Demo · 服务镜像（无 GPU、无 torch，仅 onnxruntime 推理）
# 基础镜像必须 >= 3.11：numpy 自 2.3 起不再提供 cp310 的 wheel。
# 用 3.12 而不是 3.13，是因为 onnxruntime / pillow 在 cp312 上的 wheel 覆盖最全，
# 而本地验证环境是 3.13.5——两者都在 numpy>=2.3 的支持范围内，行为一致。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，利用镜像层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝服务代码、前端与模型
COPY api ./api
COPY web ./web
COPY model ./model
COPY data/cases ./data/cases

# sqlite 数据目录（可通过 DATABASE_URL 外挂到其它位置）
RUN mkdir -p data

EXPOSE 8080

CMD ["uvicorn","api.main:app","--host","0.0.0.0","--port","8080"]
