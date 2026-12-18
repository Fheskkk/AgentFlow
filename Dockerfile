FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/
COPY seeder/ seeder/
COPY seed/ seed/

EXPOSE 8000

# 单 worker 足够（IO 密集 + asyncio）；要扩容改 --workers N，代码保持无状态即可
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
