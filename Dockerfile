# Capa de herramientas de calidad de pruebas sobre la imagen del proyecto.
ARG BASE
FROM ${BASE}
# Las versiones del proyecto se congelan como restricciones: las herramientas no pueden moverlas.
RUN python -m pip --version >/dev/null 2>&1 && pip freeze --exclude-editable | grep '==' > /tmp/proyecto.txt \
 && (command -v uv >/dev/null || pip install --no-cache-dir uv) \
 && uv pip install --system -c /tmp/proyecto.txt \
      'mutmut==3.10.0' 'pytest-cov==7.1.0' 'pytest-randomly==5.0.0' 'hypothesis==6.168.5'
ENTRYPOINT []
