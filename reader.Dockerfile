# O leitor de arquivos, sozinho: o Python, duas bibliotecas e os arquivos que ele usa. Sem a aplicação e sem o banco.
# As paredes estão em compose.reader.yaml, e o leitor não inicia sem elas. Por quê: docs/ATTACHMENTS.md.
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
COPY requirements.txt /tmp/requirements.txt
RUN grep -iE '^(pillow|pypdf)==' /tmp/requirements.txt | tr -d '\r' > /tmp/leitor.txt \
    && test "$(wc -l < /tmp/leitor.txt)" -eq 2 \
    && pip install --no-cache-dir --disable-pip-version-check --no-deps --only-binary :all: --target /bibliotecas \
        -r /tmp/leitor.txt \
    && pip uninstall --yes --quiet --root-user-action=ignore pip \
    && groupadd --gid 10001 teseu && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin teseu \
    && install -d -o 10001 -g 10001 -m 0770 /canal
ENV PYTHONPATH=/bibliotecas PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /leitor
COPY app/__init__.py app/
COPY app/attachments/__init__.py app/attachments/files.py app/attachments/inspect_file.py app/attachments/remote.py \
     app/attachments/sandbox.py app/attachments/
# Quem usa a imagem de fora do Teseu confere este número: docs/ATTACHMENTS.md, "O contrato do leitor".
LABEL teseu.reader.contract="1"
USER 10001:10001
CMD ["python", "-m", "app.attachments.remote", "/canal/leitor.sock"]
