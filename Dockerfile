FROM python:3.13-slim
WORKDIR /srv
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m app && mkdir -p var && chown -R app var
USER app
ENV PYTHONUTF8=1
EXPOSE 8000 8501
ENV HOST=0.0.0.0
CMD ["python", "run.py"]
