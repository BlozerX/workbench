FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/workbench-mpl

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 workbench \
    && chown workbench:workbench /app

COPY agents agents
COPY environment environment
COPY experiments experiments
COPY graders graders
COPY migrations migrations
COPY tasks tasks
COPY tests tests

USER workbench
EXPOSE 8000
ENTRYPOINT ["python", "-m", "experiments.runner"]
CMD ["--help"]
