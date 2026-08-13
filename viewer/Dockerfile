# Кривожопый 3D-viewer состояния сервера. Без зависимостей — HTTP из stdlib, three.js с CDN на клиенте.
FROM python:3.12-slim
COPY server.py /server.py
COPY bsp.py /bsp.py
EXPOSE 8300
ENTRYPOINT ["python", "/server.py"]
