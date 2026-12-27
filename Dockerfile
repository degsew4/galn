FROM python:3.13-slim
WORKDIR /app
COPY . .
RUN useradd -m galn && mkdir -p data && chown -R galn /app
USER galn
RUN python start.py --install
EXPOSE 8000
CMD ["python", "start.py", "--host", "0.0.0.0"]
