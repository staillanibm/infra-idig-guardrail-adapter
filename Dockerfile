# The models are part of the image: no network access at start. MODELS lists profiles of models/, separated by commas.
ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

FROM ${PYTHON_IMAGE} AS build
ARG TORCH_VERSION=2.16.0
ARG MODELS
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install torch==${TORCH_VERSION} --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt /tmp/
RUN pip install -r /tmp/requirements.txt
COPY app/fetch_model.py app/model_profile.py app/categories.py /tmp/fetch/
COPY models/ /tmp/fetch/models/
RUN python /tmp/fetch/fetch_model.py "${MODELS}" /tmp/fetch/models /models

FROM ${PYTHON_IMAGE}
ARG MODELS
LABEL org.opencontainers.image.title="idig-guardrail-adapter" \
      io.idig.guardrail-adapter.models="${MODELS}"
COPY --from=build /opt/venv /opt/venv
COPY --from=build /models /models
COPY app/ /app/
ENV PATH=/opt/venv/bin:$PATH HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HOME=/tmp/hf PYTHONUNBUFFERED=1 \
    MODELS_DIR=/models MODELS=${MODELS}
USER 10001:10001
EXPOSE 8443
ENTRYPOINT ["python", "/app/adapter.py"]
