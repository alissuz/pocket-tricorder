FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY server server
# The dashboard served at / is the same file GitHub Pages serves.
COPY index.html server/static/index.html
CMD ["sh", "server/start.sh"]
