# A aplicação e o worker, na mesma imagem. Uso e limites em docs/HOMOLOGATION.md.
# Versão e conteúdo fixos: a etiqueta diz qual é, e o digest garante que não muda.
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
COPY requirements.txt /tmp/requirements.txt
# --no-deps e o check: só entra o que está escrito e travado no arquivo, e ele precisa bastar.
# Só pacotes prontos: compilar um executaria código de instalação e pediria ferramentas que a imagem não tem.
RUN python -m venv /opt/teseu \
    && /opt/teseu/bin/pip install --no-cache-dir --disable-pip-version-check --no-deps --only-binary :all: \
        -r /tmp/requirements.txt \
    && /opt/teseu/bin/pip check \
    && /opt/teseu/bin/pip uninstall --yes --quiet pip

FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PATH=/opt/teseu/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Número fixo, sem casa nem terminal. Os arquivos são do root: o processo não consegue mudar o próprio código.
RUN groupadd --gid 10001 teseu && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin teseu
COPY --from=build /opt/teseu /opt/teseu
WORKDIR /srv/teseu
COPY pyproject.toml ./
COPY app ./app
# O disco é só de leitura em uso: sem isto, cada início compilaria tudo de novo.
RUN python -m compileall -q app
USER 10001:10001
EXPOSE 8000
# Sem senha, endereço ou chave: a configuração chega no início. Quem encerra é um sinal, e o Uvicorn o atende.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--loop", "app.runtime:new_event_loop", \
     "--no-server-header", "--no-proxy-headers", "--timeout-graceful-shutdown", "20"]
