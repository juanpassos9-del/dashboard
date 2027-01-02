import os
import sys
import time
import json
from dotenv import load_dotenv

# The script is invoked by path, so Python starts with `execution/` on sys.path.
# Add the repository root as well for imports using the `execution.*` package.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
EXECUTION_DIR = os.path.dirname(os.path.abspath(__file__))
if EXECUTION_DIR not in sys.path:
    sys.path.insert(0, EXECUTION_DIR)

from app_state_sync import get_service_client, sync_app_state_value

# Carrega chaves
load_dotenv()
supabase_url = os.getenv("SUPABASE_URL") or os.getenv("SUPABASE")
supabase_key = os.getenv("SUPABASE_SERVICE_ROLE") or os.getenv("SUPABASE_KEY") or os.getenv("SUPABASE_SERVICE")

if not supabase_url or not supabase_key:
    print("[!] Chaves do Supabase não encontradas no ambiente.")
    exit(1)

supabase = get_service_client()

def sync_to_supabase(key, value):
    try:
        sync_app_state_value(key, value, supabase)
        print(f"[*] Sincronizado com sucesso: {key}")
        return True
    except Exception as e:
        print(f"[!] Erro ao sincronizar {key}: {e}")
        return False

print("=== INICIANDO ATUALIZAÇÕES EM NUVEM ===")
critical_errors = []

# 1. IA Analista
try:
    print("\n[2/4] Atualizando IA Analista...")
    from ai_analyst import generate_macro_insight
    generate_macro_insight()
    paths = ["ai_insight.json", "execution/ai_insight.json"]
    for p in paths:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                new_insight = json.load(f)
                if not sync_to_supabase("ai_insight", new_insight):
                    raise RuntimeError("Supabase recusou a gravação de ai_insight.")
                
                # Atualiza Histórico
                try:
                    from ai_insight_history import append_direction_history

                    res = supabase.table("app_state").select("value").eq("key", "ai_insight_history").execute()
                    history = res.data[0]["value"] if res.data else []
                    updated_history, added = append_direction_history(history, new_insight)
                    if added or updated_history != history:
                        if not sync_to_supabase("ai_insight_history", updated_history):
                            raise RuntimeError("Supabase recusou a gravação de ai_insight_history.")
                except Exception as he:
                    raise RuntimeError(f"Falha ao atualizar histórico da IA: {he}") from he
            break
    else:
        raise RuntimeError("O gerador não produziu ai_insight.json.")
except Exception as e:
    print(f"[!] Erro em IA Analista: {e}")
    critical_errors.append(f"IA Analista: {e}")

# 3. Market Report
try:
    print("\n[3/4] Atualizando Market Report...")
    from market_report import generate_market_report
    report = generate_market_report()
    if report is None:
        raise RuntimeError("O gerador não produziu um Market Report.")
    paths = ["market_report.json", "execution/market_report.json"]
    report_synced = False
    for p in paths:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                if not sync_to_supabase("market_report", json.load(f)):
                    raise RuntimeError("Supabase recusou a gravação de market_report.")
                report_synced = True
            break
    if not report_synced:
        raise RuntimeError("O gerador não produziu market_report.json.")
    daily_paths = ["market_report_daily.json", "execution/market_report_daily.json"]
    for p in daily_paths:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                if not sync_to_supabase("market_report_daily", json.load(f)):
                    raise RuntimeError("Supabase recusou a gravação de market_report_daily.")
            break
except Exception as e:
    print(f"[!] Erro em Market Report: {e}")
    critical_errors.append(f"Market Report: {e}")

# 4. Calendário Econômico
# Atualizado pelo workflow dedicado economic_calendar.yml para isolar falhas
# das outras tarefas e evitar que o snapshot amplo seja sobrescrito por um feed semanal.
print("\n[4/5] Calendário Econômico: atualização delegada ao workflow dedicado.")

# 5. Fluxo Estrangeiro B3
try:
    print("\n[5/6] Atualizando Fluxo Estrangeiro B3...")
    from fetch_foreign_flow import fetch_foreign_flow, save_flow_data
    records = fetch_foreign_flow()
    if records:
        flow_data = save_flow_data(records)
        sync_to_supabase("fluxo_estrangeiro_b3", flow_data)
except Exception as e:
    print(f"[!] Erro em Fluxo Estrangeiro B3: {e}")

# 6. Boletim Focus
try:
    print("\n[6/6] Atualizando Boletim Focus (BCB)...")
    from fetch_focus import fetch_focus_bcb, save_focus_data
    focus_data = fetch_focus_bcb()
    if focus_data:
        data_to_save = save_focus_data(focus_data)
        sync_to_supabase("boletim_focus", data_to_save)
except Exception as e:
    print(f"[!] Erro no Boletim Focus: {e}")

if critical_errors:
    raise SystemExit("Atualizações críticas falharam: " + " | ".join(critical_errors))

print("\n=== ATUALIZAÇÕES COMPLETADAS COM SUCESSO ===")
