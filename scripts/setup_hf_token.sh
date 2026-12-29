#!/bin/bash
# Script para configurar Hugging Face CLI con login interactivo seguro
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

HF_BIN="$REPO_ROOT/.venv/bin/hf"
if [ ! -x "$HF_BIN" ]; then
    if command -v hf >/dev/null 2>&1; then
        HF_BIN="$(command -v hf)"
    else
        echo "❌ Error: Hugging Face CLI (hf) no encontrado en .venv/bin/hf ni en PATH" >&2
        echo "   Instala las dependencias con: uv sync --all-extras" >&2
        exit 1
    fi
fi

if [ ! -t 0 ]; then
    echo "❌ Error: Se requiere una terminal interactiva (TTY) para el login de Hugging Face." >&2
    echo "   Ejecuta este script directamente desde una terminal." >&2
    exit 1
fi

echo "🔑 Configurando Hugging Face CLI..."
echo ""
echo "Necesitas un token de Hugging Face para descargar el modelo."
echo ""
echo "1. Ve a: https://huggingface.co/settings/tokens"
echo "2. Crea un nuevo token (o usa uno existente)"
echo "3. Copia el token"
echo ""
echo "El login interactivo se abrirá a continuación. Pega tu token cuando se solicite."
echo ""

if "$HF_BIN" auth login; then
    echo "✅ Login exitoso."
    echo ""
    echo "📦 Ya puedes descargar el modelo con:"
    echo "   .venv/bin/hf download mradermacher/Novaeus-Promptist-7B-Instruct-i1-GGUF"
else
    echo "❌ Error en login. Verifica el token." >&2
    exit 1
fi
