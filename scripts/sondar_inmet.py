"""Sonda só de leitura da API de avisos do Inmet (grava uma amostra em metricas/inmet-amostra.json)."""
import json
from pathlib import Path
import requests

RAIZ = Path(__file__).resolve().parent.parent
out = {}
for nome, url in [("ativos", "https://apiprevmet3.inmet.gov.br/avisos/ativos"),
                  ("por_id", "https://apiprevmet3.inmet.gov.br/aviso/getByID/56666")]:
    try:
        r = requests.get(url, timeout=40, headers={"User-Agent": "protocolo-zero-agente"})
        out[nome] = {"status": r.status_code, "tipo": r.headers.get("content-type")}
        try:
            j = r.json()
        except ValueError:
            out[nome]["texto"] = r.text[:3000]
            continue
        def corta(x, d=0):
            if isinstance(x, dict):
                return {k: corta(v, d + 1) for k, v in x.items()}
            if isinstance(x, list):
                return [corta(v, d + 1) for v in x[:2]] + ([f"... +{len(x) - 2}"] if len(x) > 2 else [])
            if isinstance(x, str) and len(x) > 600:
                return x[:600] + f"... ({len(x)} chars)"
            return x
        out[nome]["json"] = corta(j)
    except Exception as e:  # noqa: BLE001
        out[nome] = {"erro": str(e)[:300]}
(RAIZ / "metricas" / "inmet-amostra.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False)[:2000])
