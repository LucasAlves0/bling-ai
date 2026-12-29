# Só para o ensaio de test_reader_container.py: o leitor de anexos e as duas bibliotecas dele, e mais nada.
# Não é a imagem da aplicação, e não deve ser publicada.
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ARG LIBRARIES
RUN pip install --no-cache-dir --no-deps --only-binary :all: --target /bibliotecas ${LIBRARIES}
COPY inspect_file.py /leitor/inspect_file.py
USER 10001:10001
WORKDIR /leitor
