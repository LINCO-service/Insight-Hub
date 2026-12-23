FROM python:3.12-slim
WORKDIR /app
# 中文字型：客戶基本資料表輸出 PDF 用（文泉驛正黑）
RUN apt-get update && apt-get install -y --no-install-recommends fonts-wqy-zenhei && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1
CMD exec gunicorn --bind :$PORT --workers 1 --threads 16 --timeout 60 "app:create_app()"
