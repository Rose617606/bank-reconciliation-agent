FROM python:3.11-slim

WORKDIR /app

COPY . .

RUN pip install --no-cache-dir \
    fastapi>=0.115.0 "uvicorn[standard]>=0.30.0" "sqlalchemy[asyncio]>=2.0.30" \
    asyncpg>=0.29.0 alembic>=1.13.0 pydantic>=2.7.0 pydantic-settings>=2.3.0 \
    langgraph>=0.2.0 langgraph-checkpoint-postgres>=2.0.0 openai>=1.50.0 \
    rapidfuzz>=3.9.0 chardet>=5.2.0 python-multipart>=0.0.9 pyyaml>=6.0

RUN mkdir -p uploads

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
