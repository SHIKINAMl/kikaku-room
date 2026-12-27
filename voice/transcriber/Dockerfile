FROM python:3.13-slim
RUN useradd -m -u 1000 bot && mkdir -p /voice /models && chown bot:bot /voice /models
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY transcribe.py .
USER bot
ENV PYTHONUNBUFFERED=1 HF_HOME=/models
CMD ["python", "transcribe.py"]
