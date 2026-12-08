# 가린 첨부 본문 DB: 조각을 이어 붙이고 sha256 을 맞춰 본다(12/7 플랫폼 안 호스팅)
FROM python:3.13-slim-trixie AS attach
COPY attach /a
RUN cat /a/attach_text.sqlite.part* > /attach_text.sqlite && echo '7146e1ba4cce99e3e0781ca213125b4f404f33bf6a3c396913f53db50f52fa0e  /attach_text.sqlite' | sha256sum -c -

# 실제 서버(SERVER_MODE=real). 코드와 동결 자료는 scripts/make_real_bundle.py 가 만든 묶음에서 온다.
# 비밀값(토큰, 리포트 키)은 이미지에 넣지 않고 VM 의 .env 로만 넘긴다.
FROM python:3.13-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
WORKDIR /app
# 묶음 표시. 저장소에서 바로 빌드하면 이 파일이 없어 여기서 멈춘다(가리지 않은 첨부가 들어가지 않게)
COPY BUNDLE.json ./BUNDLE.json
COPY deploy/requirements-real.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary :all: --require-hashes -r /tmp/requirements.txt
COPY src ./src
COPY ontology ./ontology
COPY data ./data
COPY --from=attach /attach_text.sqlite /app/data/attach/attach_text.sqlite
COPY attach/clause_examples.json /app/data/attach/clause_examples.json
RUN gunzip /app/data/ontology/draft/fairbid.duckdb.gz
USER 65534:65534
ENV ALLOWED_HOSTS=* ATTACH_TEXT_DB=/app/data/attach/attach_text.sqlite
ENV HOST=0.0.0.0 PORT=8000 SERVER_MODE=real TRUST_PROXY=1
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["python", "-m", "src.server"]
