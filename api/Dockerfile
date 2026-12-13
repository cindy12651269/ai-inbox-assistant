FROM python:3.12-slim
# OCR: tesseract reads the text, poppler (pdftoppm) renders PDF pages to images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr poppler-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml .
COPY app ./app
COPY alembic.ini .
COPY migrations ./migrations
COPY start.sh .
RUN pip install --no-cache-dir .
RUN useradd --system --no-create-home app
USER app
CMD ["sh", "start.sh"]
