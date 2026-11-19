FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# Huella de voz (services/voiceprint.py): WeSpeaker ResNet34 en ONNX, corre en
# la CPU del servidor. Se baja en el build y se verifica.
RUN mkdir -p /app/models \
    && curl -fsSL -o /app/models/wespeaker_en_voxceleb_resnet34.onnx \
       https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx \
    && echo "5ef208a9da1453335308a6b6f4e6dfbd7e183a38b604de0a57664f45d257fe94  /app/models/wespeaker_en_voxceleb_resnet34.onnx" \
       | sha256sum -c -

# Índice de búsqueda (services/embeddings.py): multilingual-e5-small (MIT) en
# ONNX de 8 bits (118 MB) y su vocabulario; corre en la CPU del servidor y se
# usa solo con LOCAL_EMBEDDINGS=true. Versiones fijas y verificadas.
RUN curl -fsSL -o /app/models/multilingual-e5-small-int8.onnx \
       https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/onnx/model_quantized.onnx \
    && curl -fsSL -o /app/models/multilingual-e5-small.spm \
       https://huggingface.co/intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3/sentencepiece.bpe.model \
    && echo "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193  /app/models/multilingual-e5-small-int8.onnx" \
       | sha256sum -c - \
    && echo "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865  /app/models/multilingual-e5-small.spm" \
       | sha256sum -c -

COPY . .

EXPOSE 8000
CMD ["uvicorn", "echo_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
