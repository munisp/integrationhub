FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py ./
RUN useradd --system --uid 10001 simulator
USER simulator
EXPOSE 8080
CMD ["python", "-u", "server.py"]
