FROM python:3.12-slim

WORKDIR /app

# Install system dependencies for LaTeX compilation
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create directories for persistence
RUN mkdir -p /app/tasks /app/translations

EXPOSE 8080

CMD ["python", "app.py"]
