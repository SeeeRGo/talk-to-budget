FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py agent.py business.py finance.py research.py llm.py mcp.py voice.py ./
COPY static/ ./static/
USER 65534:65534
CMD ["python", "app.py", "--host", "0.0.0.0"]
