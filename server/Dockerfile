FROM python:3.12-slim
COPY requirements.txt /opt/fire-free/
RUN pip install --no-cache-dir --only-binary=:all: -r /opt/fire-free/requirements.txt
COPY *.py dj-stimme.* /opt/fire-free/
ENV FF_HOME=/config HOME=/config/.home PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /config
EXPOSE 8095
HEALTHCHECK --interval=2m --timeout=10s --start-period=2m CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/health', timeout=8)"]
CMD ["sh", "-c", "mkdir -p /config/.home && exec python -u /opt/fire-free/trailers.py"]
