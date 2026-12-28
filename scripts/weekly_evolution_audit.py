#!/usr/bin/env python3
"""Read-only weekly architecture and quality audit for WET/Hermes."""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = [
    "backend/app/main.py", "backend/app/core/config.py", "worker/main.py",
    "frontend/src/main.jsx", "frontend/src/api.js", "render.yaml",
    "pyproject.toml", "WET/GUIA_MESTRE.md",
]
VIDEO_EXPECTED = [
    "backend/app/api_youtube.py", "backend/app/services/video_factory.py",
    "worker/video_jobs.py", "supabase/migrations",
]
def git(*args: str) -> str:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "indisponível"

def main() -> None:
    lines = [
        "# WET — Relatório semanal de evolução",
        "",
        f"- Data UTC: {datetime.now(timezone.utc).isoformat()}",
        f"- Branch: {git('branch', '--show-current')}",
        f"- Commit: {git('rev-parse', '--short', 'HEAD')}",
        "",
        "## Integridade da base",
    ]
    for item in REQUIRED:
        lines.append(f"- {'OK' if (ROOT / item).exists() else 'FALTA'} — {item}")
    lines += ["", "## Componentes da fábrica de vídeos (inventário estático)"]
    for item in VIDEO_EXPECTED:
        lines.append(f"- {'ENCONTRADO' if (ROOT / item).exists() else 'AINDA NÃO LOCALIZADO'} — {item}")
    lines += [
        "", "## Verificações",
        "- Este relatório é uma inspeção estática; não comprova OAuth, upload, render no worker ou deploy.",
        "- Não consulta nem imprime valores de secrets.",
        "- Não chama APIs pagas, não altera código, não muda orçamento e não publica conteúdo.",
        "- Findings devem ser convertidos em tarefas/PRs separados, com testes e revisão.",
        "", "## Próxima ação",
        "Priorizar bloqueios que impedem um vídeo real de atravessar o pipeline hospedado, do job persistido ao upload privado no YouTube.",
    ]
    report = "\n".join(lines) + "\n"
    Path("wet-weekly-evolution-report.md").write_text(report, encoding="utf-8")
    print(report)
    try:
        import os
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report)
    except Exception:
        pass
if __name__ == "__main__":
    main()
