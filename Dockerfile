FROM python:3.12-slim

# yt-dlp needs a JavaScript runtime to solve YouTube's player challenges.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV DEEPCUT_CONFIG=/config PYTHONUNBUFFERED=1
VOLUME /config
EXPOSE 8077
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8077/manifest.webmanifest')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8077", "--proxy-headers", "--forwarded-allow-ips", "*"]
