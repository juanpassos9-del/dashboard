import streamlit as st
import streamlit.components.v1 as components
import extra_streamlit_components as stx

import os
import base64
import html
import difflib
import json
import math
import re
import time
import unicodedata
import pandas as pd
import textwrap
import requests
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo
from supabase import create_client, Client
from execution.auth_cookie import InvalidAuthCookie, decrypt_refresh_token, encrypt_refresh_token, read_browser_cookie

try:
    from execution.source_health import get_source_health, mark_source
except Exception:
    def mark_source(*args, **kwargs):
        return None

    def get_source_health(*args, **kwargs):
        return {}

from execution.quote_freshness import quote_freshness_label
from execution.di_curve import di_curve_representatives, extract_di_contracts
from execution.page_access import enforce_page_access, pages_for_user
from execution.market_quote_refresh import MarketQuoteRefreshCoordinator
from execution.market_realtime import apply_global_realtime_overlay, global_market_subscriptions
from execution.terminal_market_intelligence import (
    age_seconds_since,
    audit_rtd_payload,
    build_terminal_market_brief,
    format_age,
    rtd_number,
    rtd_text,
)
from execution.fx_intelligence import (
    build_fx_intraday_correlation_rows,
    build_fx_market_brief,
    build_fx_macro_correlation_rows,
    currency_strength_from_pair_returns,
)
# ── Configuração da Página ──────────────────────────────────────────────────
st.set_page_config(page_title="Terminal TTS | Inteligência", layout="wide")

_market_quote_refresh_coordinator = MarketQuoteRefreshCoordinator()

# ── Supabase ────────────────────────────────────────────────────────────────
def get_supabase_url_value() -> str:
    for name in ("SUPABASE_URL", "SUPABASE"):
        try:
            value = st.secrets.get(name, "")
            if value:
                return str(value)
        except Exception:
            pass
        value = os.environ.get(name, "")
        if value:
            return str(value)
    return ""


def get_supabase_key_value() -> str:
    for name in ("SUPABASE_SERVICE_ROLE", "SUPABASE_KEY", "SUPABASE_SERVICE"):
        try:
            value = st.secrets.get(name, "")
            if value:
                return str(value)
        except Exception:
            pass
        value = os.environ.get(name, "")
        if value:
            return str(value)
    return ""


def get_auth_cookie_secret() -> str:
    for name in ("AUTH_COOKIE_SECRET", "SUPABASE_SERVICE_ROLE", "SUPABASE_SERVICE"):
        try:
            value = st.secrets.get(name, "")
            if value:
                return str(value)
        except Exception:
            pass
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


@st.cache_resource
def init_supabase() -> Client:
    try:
        url = get_supabase_url_value()
        key = get_supabase_key_value()
        if not url or not key:
            st.error("🔑 Credenciais do Supabase não encontradas. Verifique os segredos.")
            return None
        return create_client(url, key)
    except Exception as e:
        st.error(f"🌐 Falha na conexão com o Banco de Dados: {e}")
        return None

supabase = init_supabase()


LOCAL_TMP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".tmp")


# Acesso temporariamente publico; volte para True para reativar o login.
AUTH_REQUIRED = False
AUTH_COOKIE_NAME = "tts_auth_refresh_v1"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 60 * 60
APP_STATE_ALLOWED_KEYS = {
    "ai_insight",
    "ai_insight_history",
    "boletim_focus",
    "b3_settlements",
    "calendario_economico",
    "dados_mercado",
    "financial_juice_news",
    "fluxo_estrangeiro_b3",
    "manual_trades",
    "market_report",
    "market_report_daily",
    "mercados_globais",
    "lse_realtime_quotes",
    "lse_diagnostics",
    "ewz_plotly_ohlcv",
    "ewz_gamma_history",
    "qqq_gamma_history",
    "market_news_feed",
    "monitor_br_vintages",
    "regime_juros",
    "risk_manual_trades",
    "summary_calendar_scenario_history",
}


def safe_external_url(value: Any, fallback: str = "#") -> str:
    """Return an escaped http(s) URL for HTML anchors."""
    raw = str(value or "").strip()
    if raw.startswith(("http://", "https://")):
        return html.escape(raw, quote=True)
    return html.escape(fallback, quote=True)


def _auth_rerun():
    try:
        st.rerun()
    except Exception:
        st.experimental_rerun()


def _auth_user_email(user) -> str:
    if not user:
        return ""
    if isinstance(user, dict):
        return user.get("email", "") or ""
    return getattr(user, "email", "") or ""


def _auth_user_id(user) -> str:
    if not user:
        return ""
    if isinstance(user, dict):
        return user.get("id", "") or ""
    return getattr(user, "id", "") or ""


def _auth_user_phone(user) -> str:
    if not user:
        return ""
    metadata = user.get("user_metadata", {}) if isinstance(user, dict) else getattr(user, "user_metadata", {}) or {}
    return metadata.get("phone", "") or metadata.get("celular", "") or ""


def _auth_user_matches_email(user, email: str) -> bool:
    return _auth_user_email(user).strip().lower() == email.strip().lower()


def find_auth_user_by_email(email: str):
    if not supabase or not email:
        return None
    try:
        response = supabase.auth.admin.list_users(page=1, per_page=1000)
        users = getattr(response, "users", None)
        if users is None:
            users = response if isinstance(response, list) else []
        for user in users or []:
            if _auth_user_matches_email(user, email):
                return user
    except Exception:
        return None
    return None


def confirm_auth_user_email(email: str):
    user = find_auth_user_by_email(email)
    user_id = _auth_user_id(user)
    if not user_id:
        return False, "Nao consegui localizar esse email no Supabase Auth para confirmar."
    try:
        response = supabase.auth.admin.update_user_by_id(user_id, {"email_confirm": True})
        confirmed_user = getattr(response, "user", None) or user
        return True, confirmed_user
    except Exception as e:
        return False, f"Nao consegui confirmar o email automaticamente: {e}"


def get_existing_profile(user_id: str):
    if not supabase or not user_id:
        return None
    try:
        response = supabase.table("profiles").select("role,is_active").eq("user_id", user_id).limit(1).execute()
        if response.data:
            return response.data[0]
    except Exception:
        return None
    return None


def upsert_auth_profile(user, phone: str = "", role: str = ""):
    if not supabase or not user:
        return None
    user_id = _auth_user_id(user)
    email = _auth_user_email(user)
    if not user_id or not email:
        return None
    try:
        existing_profile = get_existing_profile(user_id)
        resolved_role = (existing_profile or {}).get("role") or role or "member"
        payload = {
            "user_id": user_id,
            "email": email,
            "phone": phone or _auth_user_phone(user),
            "role": resolved_role,
            "is_active": (existing_profile or {}).get("is_active", True),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        response = supabase.table("profiles").upsert(payload, on_conflict="user_id").execute()
        return response
    except Exception as e:
        return f"Tabela profiles indisponivel: {e}"


def _session_auth_client():
    client = st.session_state.get("auth_client")
    if client is None:
        url = get_supabase_url_value()
        key = get_supabase_key_value()
        if not url or not key:
            return None
        client = create_client(url, key)
        st.session_state["auth_client"] = client
    return client


def _auth_cookie_manager():
    manager = st.session_state.get("_auth_cookie_manager")
    is_initial_read = manager is None
    if manager is None:
        manager = stx.CookieManager(key="tts_auth_cookie_manager")
        st.session_state["_auth_cookie_manager"] = manager
    return manager, is_initial_read


def _is_invalid_refresh_token_error(error) -> bool:
    message = str(error).lower()
    return "refresh token" in message and any(
        word in message for word in ("invalid", "expired", "not found")
    )


def _read_auth_cookie():
    try:
        value = st.context.cookies.get(AUTH_COOKIE_NAME)
        if value:
            return value
    except Exception:
        pass
    try:
        manager, is_initial_read = _auth_cookie_manager()
        return read_browser_cookie(manager, AUTH_COOKIE_NAME, initial_read=is_initial_read)
    except Exception:
        return None


def _delete_auth_cookie():
    st.session_state["auth_cookie_skip_restore"] = True
    try:
        manager, _ = _auth_cookie_manager()
        manager.delete(AUTH_COOKIE_NAME, key="tts_auth_cookie_delete")
    except Exception:
        pass


def _persist_auth_refresh_token(session) -> bool:
    refresh_token = getattr(session, "refresh_token", None)
    secret = get_auth_cookie_secret()
    if not refresh_token:
        st.session_state["auth_persistence_error"] = "O Supabase nao retornou um refresh token."
        return False
    if not secret:
        st.session_state["auth_persistence_error"] = "AUTH_COOKIE_SECRET ou chave de servico ausente nas Secrets."
        return False
    try:
        encrypted_value = encrypt_refresh_token(secret, refresh_token)
        expires_at = datetime.now() + timedelta(seconds=AUTH_COOKIE_MAX_AGE)
        manager, _ = _auth_cookie_manager()
        manager.set(
            AUTH_COOKIE_NAME,
            encrypted_value,
            key="tts_auth_cookie_set",
            path="/",
            expires_at=expires_at,
            max_age=AUTH_COOKIE_MAX_AGE,
            secure=True,
            same_site="strict",
        )
        st.session_state.pop("auth_persistence_error", None)
        return True
    except Exception as error:
        st.session_state["auth_persistence_error"] = (
            f"Falha ao gravar o cookie ({type(error).__name__})."
        )
        return False


def _restore_auth_session_from_cookie() -> bool:
    if st.session_state.get("auth_cookie_skip_restore"):
        return False
    encrypted_value = _read_auth_cookie()
    if not encrypted_value:
        return False

    secret = get_auth_cookie_secret()
    if not secret:
        _delete_auth_cookie()
        st.session_state["auth_restore_error"] = "Sessao salva indisponivel. Entre novamente."
        return False
    try:
        refresh_token = decrypt_refresh_token(secret, str(encrypted_value), AUTH_COOKIE_MAX_AGE)
    except InvalidAuthCookie:
        _delete_auth_cookie()
        st.session_state["auth_restore_error"] = "Sua sessao expirou. Entre novamente."
        return False
    if not refresh_token:
        _delete_auth_cookie()
        st.session_state["auth_restore_error"] = "Sua sessao salva e invalida. Entre novamente."
        return False

    client = _session_auth_client()
    if not client:
        st.session_state["auth_restore_error"] = "Nao foi possivel conectar ao Supabase para restaurar a sessao."
        return False
    try:
        response = client.auth.refresh_session(refresh_token)
        user = getattr(response, "user", None)
        session = getattr(response, "session", None)
        error = _store_authenticated_session(user, session, client)
        if error:
            _delete_auth_cookie()
            st.session_state["auth_restore_error"] = error
            return False
        return True
    except Exception as e:
        if _is_invalid_refresh_token_error(e):
            _delete_auth_cookie()
            st.session_state["auth_restore_error"] = "Sua sessao expirou. Entre novamente."
        else:
            st.session_state["auth_restore_error"] = "Nao foi possivel validar a sessao salva. Tente novamente."
        return False


def _clear_auth_session():
    for key in (
        "auth_user", "auth_session", "auth_role", "auth_client",
        "auth_validated_at", "auth_loading_message", "auth_loading_until",
        "auth_persistence_warning", "auth_persistence_error",
    ):
        st.session_state.pop(key, None)


def _store_authenticated_session(user, session, client):
    user_id = _auth_user_id(user)
    if not user_id or not getattr(session, "access_token", None):
        return "Login nao retornou usuario. Verifique email/senha."

    profile = get_existing_profile(user_id)
    if not profile:
        # Legacy Auth users receive member access; privilege must come from profiles.role.
        upsert_auth_profile(user)
        profile = get_existing_profile(user_id)
    if not profile or profile.get("is_active") is not True:
        try:
            client.auth.sign_out()
        except Exception:
            pass
        return "Acesso indisponivel. Verifique se sua conta esta ativa com o administrador."

    role = str(profile.get("role") or "")
    if role not in {"admin", "member"}:
        return "Perfil de acesso invalido. Contate o administrador."

    st.session_state["auth_user"] = user
    st.session_state["auth_session"] = session
    st.session_state["auth_role"] = role
    st.session_state["auth_validated_at"] = time.time()
    st.session_state["auth_cookie_skip_restore"] = False
    st.session_state.pop("auth_restore_error", None)
    if not _persist_auth_refresh_token(session):
        details = st.session_state.get("auth_persistence_error")
        st.session_state["auth_persistence_warning"] = f"Este login nao sera lembrado apos atualizar. {details or ''}"
    else:
        st.session_state.pop("auth_persistence_warning", None)
    return None


def auth_sign_in(email: str, password: str):
    if not supabase:
        return None, "Conexao Supabase indisponivel."
    try:
        client = _session_auth_client()
        if not client:
            return None, "Configuracao de autenticacao indisponivel."
        response = client.auth.sign_in_with_password({"email": email, "password": password})
        user = getattr(response, "user", None)
        session = getattr(response, "session", None)
        error = _store_authenticated_session(user, session, client)
        return None, error
    except Exception as e:
        error_text = str(e)
        if "email not confirmed" in error_text.lower():
            confirmed, result = confirm_auth_user_email(email)
            if confirmed:
                try:
                    client = _session_auth_client()
                    response = client.auth.sign_in_with_password({"email": email, "password": password})
                    user = getattr(response, "user", None)
                    session = getattr(response, "session", None)
                    return None, _store_authenticated_session(user, session, client)
                except Exception as retry_error:
                    return None, f"Email confirmado, mas o login ainda falhou: {retry_error}"
            return None, result
        return None, f"Falha no login: {e}"


@st.cache_data(show_spinner=False)
def load_asset_data_uri(path: str) -> str:
    try:
        if not os.path.exists(path):
            return ""
        ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
        mime = "jpeg" if ext in {"jpg", "jpeg"} else ext
        with open(path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode("ascii")
        return f"data:image/{mime};base64,{encoded}"
    except Exception:
        return ""


def render_auth_loading(message: str = "Validando acesso...", submessage: str = "Carregando Terminal Global"):
    logo_path = os.path.join(os.path.dirname(__file__), "assets", "trading_strategy_logo_login.png")
    logo_data_uri = load_asset_data_uri(logo_path)
    logo_html = (
        f'<img class="tts-loading-logo" src="{logo_data_uri}" alt="Trading Strategy">'
        if logo_data_uri else
        '<div class="tts-loading-logo-fallback">TTS</div>'
    )
    st.markdown(
        """
        <style>
          .tts-loading-box {
            margin: 14px 0 4px;
            border: 1px solid rgba(56,189,248,.24);
            border-radius: 12px;
            background: linear-gradient(135deg, rgba(15,23,42,.96), rgba(2,8,23,.96));
            padding: 16px;
            display: flex;
            align-items: center;
            gap: 14px;
            box-shadow: inset 0 1px 0 rgba(255,255,255,.06), 0 12px 28px rgba(0,0,0,.24);
          }
          .tts-loading-mark {
            width: 58px;
            height: 58px;
            border-radius: 999px;
            overflow: hidden;
            border: 1px solid rgba(183,186,183,.25);
            background: #1b1b29;
            position: relative;
            flex: 0 0 auto;
          }
          .tts-loading-mark::after {
            content: "";
            position: absolute;
            inset: -2px;
            border-radius: 999px;
            border: 2px solid transparent;
            border-top-color: #38BDF8;
            border-right-color: rgba(56,189,248,.38);
            animation: tts-spin .9s linear infinite;
          }
          .tts-loading-logo {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
          }
          .tts-loading-logo-fallback {
            width: 100%;
            height: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
            color: #CBD5E1;
            font-weight: 950;
          }
          .tts-loading-title {
            color: #F8FAFC;
            font-size: .92rem;
            font-weight: 950;
          }
          .tts-loading-sub {
            color: #94A3B8;
            font-size: .76rem;
            font-weight: 750;
            margin-top: 3px;
          }
          .tts-loading-bar {
            margin-top: 9px;
            width: 100%;
            height: 4px;
            border-radius: 999px;
            overflow: hidden;
            background: rgba(148,163,184,.16);
          }
          .tts-loading-bar span {
            display: block;
            height: 100%;
            width: 42%;
            border-radius: 999px;
            background: linear-gradient(90deg, #38BDF8, #22C55E);
            animation: tts-slide 1.2s ease-in-out infinite;
          }
          @keyframes tts-spin { to { transform: rotate(360deg); } }
          @keyframes tts-slide {
            0% { transform: translateX(-115%); }
            55% { transform: translateX(95%); }
            100% { transform: translateX(245%); }
          }
        </style>
        <div class="tts-loading-box">
          <div class="tts-loading-mark">__LOGO_HTML__</div>
          <div style="min-width:0; flex:1;">
            <div class="tts-loading-title">__MESSAGE__</div>
            <div class="tts-loading-sub">__SUBMESSAGE__</div>
            <div class="tts-loading-bar"><span></span></div>
          </div>
        </div>
        """.replace("__LOGO_HTML__", logo_html)
        .replace("__MESSAGE__", html.escape(message))
        .replace("__SUBMESSAGE__", html.escape(submessage)),
        unsafe_allow_html=True,
    )


def render_auth_top_loading(message: str = "Carregando dashboard..."):
    st.markdown(
        """
        <style>
          .tts-top-loading {
            margin: 0 0 8px;
            border: 1px solid rgba(56,189,248,.16);
            border-radius: 8px;
            background: rgba(15,23,42,.72);
            padding: 8px 10px;
            display: flex;
            align-items: center;
            gap: 9px;
            color: #CBD5E1;
            font-size: .76rem;
            font-weight: 850;
          }
          .tts-top-loading-dot {
            width: 8px;
            height: 8px;
            border-radius: 999px;
            background: #22C55E;
            box-shadow: 0 0 10px rgba(34,197,94,.75);
            flex: 0 0 auto;
            animation: tts-top-pulse 1s ease-in-out infinite;
          }
          .tts-top-loading-bar {
            width: 80px;
            height: 3px;
            border-radius: 999px;
            overflow: hidden;
            background: rgba(148,163,184,.16);
            margin-left: auto;
          }
          .tts-top-loading-bar span {
            display: block;
            width: 45%;
            height: 100%;
            border-radius: 999px;
            background: #38BDF8;
            animation: tts-top-slide 1s ease-in-out infinite;
          }
          @keyframes tts-top-pulse {
            0%, 100% { opacity: .45; transform: scale(.9); }
            50% { opacity: 1; transform: scale(1.08); }
          }
          @keyframes tts-top-slide {
            0% { transform: translateX(-110%); }
            100% { transform: translateX(230%); }
          }
        </style>
        <div class="tts-top-loading">
          <span class="tts-top-loading-dot"></span>
          <span>__MESSAGE__</span>
          <span class="tts-top-loading-bar"><span></span></span>
        </div>
        """.replace("__MESSAGE__", html.escape(message)),
        unsafe_allow_html=True,
    )


def render_auth_screen():
    logo_path = os.path.join(os.path.dirname(__file__), "assets", "trading_strategy_logo_login.png")
    logo_data_uri = load_asset_data_uri(logo_path)
    logo_html = (
        f'<img class="tts-auth-logo" src="{logo_data_uri}" alt="Trading Strategy">'
        if logo_data_uri else
        '<div class="tts-auth-logo-fallback">TTS</div>'
    )
    st.markdown(
        """
        <style>
          [data-testid="stSidebar"] { display:none; }
          .stApp {
            background:
              radial-gradient(circle at 50% 18%, rgba(148,163,184,.12), transparent 28rem),
              linear-gradient(135deg, #151522 0%, #080b13 58%, #05070d 100%);
          }
          .tts-auth-wrap {
            min-height: 82vh;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 34px 0;
          }
          .tts-auth-card {
            width: min(560px, 100%);
            border: 1px solid rgba(148,163,184,.18);
            border-radius: 14px;
            background:
              linear-gradient(180deg, rgba(31,31,45,.96) 0%, rgba(10,14,25,.98) 100%);
            box-shadow: 0 30px 80px rgba(0,0,0,.42), inset 0 1px 0 rgba(255,255,255,.07);
            padding: 30px;
          }
          .tts-auth-logo-box {
            display:flex;
            justify-content:center;
            align-items:center;
            margin:0 auto 20px;
            width:178px;
            height:178px;
            border:1px solid rgba(183,186,183,.22);
            border-radius:999px;
            background:#1b1b29;
            box-shadow:
              0 20px 50px rgba(0,0,0,.32),
              inset 0 1px 0 rgba(255,255,255,.06);
            overflow:hidden;
          }
          .tts-auth-logo {
            width:100%;
            height:100%;
            object-fit:cover;
            display:block;
          }
          .tts-auth-logo-fallback {
            width:112px;
            height:112px;
            border-radius:999px;
            display:flex;
            align-items:center;
            justify-content:center;
            border:2px solid #b7bab7;
            color:#b7bab7;
            font-size:1.6rem;
            font-weight:950;
          }
          .tts-auth-brand {
            color:#f8fafc;
            font-size:1.65rem;
            font-weight:950;
            letter-spacing:.02em;
            margin-bottom:4px;
            text-align:center;
          }
          .tts-auth-sub {
            color:#94a3b8;
            font-size:.9rem;
            font-weight:700;
            margin-bottom:20px;
            text-align:center;
          }
          .tts-auth-pill {
            display:flex;
            width:max-content;
            margin:0 auto 14px;
            color:#38bdf8;
            background:rgba(56,189,248,.09);
            border:1px solid rgba(56,189,248,.22);
            border-radius:999px;
            padding:5px 9px;
            font-size:.72rem;
            font-weight:900;
            letter-spacing:.05em;
            text-transform:uppercase;
          }
          div[data-testid="stForm"] {
            border:1px solid rgba(148,163,184,.14);
            background:rgba(2,6,23,.24);
            border-radius:10px;
            padding:14px;
          }
          .stButton > button, .stFormSubmitButton > button {
            border-radius:8px;
            font-weight:950;
          }
        </style>
        <div class="tts-auth-wrap">
          <div class="tts-auth-card">
            <div class="tts-auth-logo-box">__LOGO_HTML__</div>
            <div class="tts-auth-pill">Acesso restrito</div>
            <div class="tts-auth-brand">Terminal TTS</div>
            <div class="tts-auth-sub">Trading Strategy | Mercado como voce nunca viu</div>
        """.replace("__LOGO_HTML__", logo_html),
        unsafe_allow_html=True,
    )
    restore_error = st.session_state.pop("auth_restore_error", None)
    if restore_error:
        st.warning(restore_error)
    with st.form("auth_login_form"):
        email = st.text_input("Email", key="auth_login_email").strip().lower()
        password = st.text_input("Senha", type="password", key="auth_login_password")
        submitted = st.form_submit_button("Entrar", use_container_width=True)
    if submitted:
        if not email or not password:
            st.error("Informe email e senha.")
        else:
            render_auth_loading("Validando acesso...", "Conectando ao Supabase e preparando seu terminal.")
            with st.spinner("Abrindo dashboard..."):
                _, error = auth_sign_in(email, password)
            if error:
                st.session_state.pop("auth_loading_message", None)
                st.error(error)
            else:
                st.session_state["auth_loading_message"] = "Carregando dashboard..."
                st.session_state["auth_loading_until"] = time.time() + 8.0
                # The cookie component reruns Streamlit after the browser stores the cookie.
    st.stop()


def require_authenticated_user():
    if not AUTH_REQUIRED:
        return None

    user = st.session_state.get("auth_user")
    if user:
        client = _session_auth_client()
        session = st.session_state.get("auth_session")
        if not client or not session:
            _clear_auth_session()
            render_auth_screen()

        try:
            expires_at = getattr(session, "expires_at", None)
            refresh_token = getattr(session, "refresh_token", None)
            if expires_at and float(expires_at) <= time.time() + 30:
                if not refresh_token:
                    _clear_auth_session()
                    render_auth_screen()
                try:
                    refreshed = client.auth.refresh_session(refresh_token)
                except Exception as refresh_error:
                    if _is_invalid_refresh_token_error(refresh_error):
                        _delete_auth_cookie()
                        _clear_auth_session()
                        st.session_state["auth_restore_error"] = "Sua sessao expirou. Entre novamente."
                        render_auth_screen()
                    raise
                session = getattr(refreshed, "session", None)
                user = getattr(refreshed, "user", None)
                if not session or not user:
                    _delete_auth_cookie()
                    _clear_auth_session()
                    render_auth_screen()
                error = _store_authenticated_session(user, session, client)
                if error:
                    _delete_auth_cookie()
                    _clear_auth_session()
                    st.session_state["auth_restore_error"] = error
                    render_auth_screen()

            if time.time() - float(st.session_state.get("auth_validated_at", 0)) >= 60:
                access_token = getattr(session, "access_token", None)
                verified = client.auth.get_user(access_token) if access_token else None
                user = getattr(verified, "user", None)
                profile = get_existing_profile(_auth_user_id(user)) if user else None
                if not profile or profile.get("is_active") is not True:
                    _clear_auth_session()
                    render_auth_screen()
                role = str(profile.get("role") or "")
                if role not in {"admin", "member"}:
                    _clear_auth_session()
                    render_auth_screen()
                st.session_state["auth_user"] = user
                st.session_state["auth_role"] = role
                st.session_state["auth_validated_at"] = time.time()
            return user
        except Exception:
            st.error("Nao foi possivel validar seu acesso. O dashboard permanece bloqueado; tente novamente em instantes.")
            st.stop()
    if _restore_auth_session_from_cookie():
        return st.session_state.get("auth_user")
    render_auth_screen()


def start_post_auth_loading():
    loading_message = st.session_state.get("auth_loading_message", "")
    loading_until = float(st.session_state.get("auth_loading_until", 0) or 0)
    if not loading_message or time.time() > loading_until:
        st.session_state.pop("auth_loading_message", None)
        st.session_state.pop("auth_loading_until", None)
        return None
    placeholder = st.empty()
    with placeholder:
        render_auth_top_loading(loading_message)
    return placeholder


def stop_post_auth_loading(placeholder):
    if placeholder is not None:
        placeholder.empty()
    st.session_state.pop("auth_loading_message", None)
    st.session_state.pop("auth_loading_until", None)


def fetch_app_state(key: str):
    if key not in APP_STATE_ALLOWED_KEYS:
        print(f"[SECURITY] app_state read blocked for unexpected key: {key}")
        return None
    # Busca dados no Supabase com tratamento de erro e redundancia.
    if not supabase: return None
    try:
        response = supabase.table("app_state").select("value").eq("key", key).execute()
        if response.data and len(response.data) > 0:
            return response.data[0]["value"]
    except Exception as e:
        print(f"[ERROR] Fetch {key}: {e}")
    return None


def fetch_app_state_record(key: str):
    """Return one app_state value and its database update timestamp."""
    if key not in APP_STATE_ALLOWED_KEYS or not supabase:
        return None
    try:
        response = supabase.table("app_state").select("value,updated_at").eq("key", key).limit(1).execute()
        return response.data[0] if response.data else None
    except Exception as e:
        print(f"[ERROR] Fetch metadata {key}: {e}")
        return None


def has_supabase_service_role() -> bool:
    return bool(get_supabase_key_value())


def sync_app_state_value(key: str, value) -> tuple[bool, str]:
    """Sincroniza app_state sem derrubar a UI quando o Supabase bloquear RLS."""
    if key not in APP_STATE_ALLOWED_KEYS:
        return False, f"Chave app_state nao permitida para sincronizacao: {key}"
    if not supabase:
        return False, "Supabase indisponivel."
    try:
        supabase.table("app_state").upsert({
            "key": key,
            "value": value,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).execute()
        return True, ""
    except Exception as e:
        message = str(e)
        if "row-level security" in message.lower() or "42501" in message:
            if not has_supabase_service_role():
                return False, "RLS bloqueou o salvamento online. Configure SUPABASE_SERVICE no Streamlit Secrets com uma chave server/service ou aplique a policy de app_state."
            return False, "RLS bloqueou o salvamento online mesmo com Supabase configurado. Verifique policies da tabela app_state."
        return False, message


@st.cache_data(ttl=2, show_spinner=False)
def fetch_app_state_fast(key: str):
    """Cache curto para dados RTD usados por mais de um fragmento."""
    return fetch_app_state(key)

@st.cache_data(ttl=30, show_spinner=False)
def fetch_app_state_cached(key: str):
    """Cache de fallback para evitar consultas repetidas ao Supabase."""
    return fetch_app_state(key)

def _apply_lse_realtime_quotes(global_data):
    if not isinstance(global_data, dict):
        return global_data
    realtime = fetch_app_state_cached("lse_realtime_quotes")
    quotes = realtime.get("quotes") if isinstance(realtime, dict) else None
    if not isinstance(quotes, dict) or not quotes:
        return global_data

    max_age = 420
    changed = 0
    data = json.loads(json.dumps(global_data))
    for rows in (data.get("categories") or {}).values():
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").upper()
            quote = quotes.get(symbol)
            if not quote:
                continue
            age = quote.get("age_seconds")
            if age is not None and float(age) > max_age:
                continue
            price = quote.get("price")
            if price is None:
                continue
            item.update({
                "price": price,
                "source": "London Strategic Edge",
                "source_symbol": quote.get("source_symbol") or symbol,
                "source_timestamp": quote.get("source_timestamp"),
                "age_seconds": age,
                "change_5m": quote.get("change_5m", item.get("change_5m")),
            })
            if quote.get("prev_close"):
                item["prev_close"] = quote.get("prev_close")
                try:
                    item["change"] = round(((float(price) - float(quote["prev_close"])) / float(quote["prev_close"])) * 100, 2)
                except Exception:
                    pass
            changed += 1
    if changed:
        data.setdefault("metadata", {})["lse_realtime_overlay"] = {
            "quotes": changed,
            "updated_at": realtime.get("updated_at"),
        }
        mark_source("London Realtime", "ok", rows=changed, message="Overlay London aplicado ao painel.", source="LSE app_state")
    return data

@st.cache_data(ttl=300, show_spinner=False)
def fetch_di_futuro_cached_for_ui():
    try:
        from execution.fetch_di_futuro import build_di_futuro_payload
        return build_di_futuro_payload()
    except Exception as exc:
        print(f"[WARN] DI Futuro UI fallback unavailable: {exc}")
        return None

def _global_market_payload_age_seconds(global_data) -> float | None:
    if not isinstance(global_data, dict):
        return None
    metadata = global_data.get("metadata") or {}
    raw_timestamp = metadata.get("generated_at_utc") or metadata.get("full_timestamp")
    if not raw_timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw_timestamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            # Legacy cloud snapshots used UTC without an explicit offset.
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def get_global_markets_data():
    """Read the shared snapshot and request background recovery when it goes stale."""
    cached_data = fetch_app_state_cached("mercados_globais")
    if not cached_data:
        _market_quote_refresh_coordinator.request_if_stale(
            None, _refresh_global_market_snapshot
        )
        mark_source("Mercados Globais Cache", "error", message="Snapshot ainda não publicado pelo coletor central.", source="Supabase app_state")
        return None

    rows = sum(len(v) for v in (cached_data.get("categories", cached_data) or {}).values() if isinstance(v, list))
    age_seconds = _global_market_payload_age_seconds(cached_data)
    if age_seconds is not None and age_seconds <= 15 * 60:
        mark_source("Mercados Globais Cache", "ok", message="Snapshot central recente do Supabase.", rows=rows, source="Supabase app_state")
    else:
        age_label = f"{int(age_seconds // 60)} min" if age_seconds is not None else "idade desconhecida"
        refresh_started = _market_quote_refresh_coordinator.request_if_stale(
            age_seconds, _refresh_global_market_snapshot
        )
        refresh_status = _market_quote_refresh_coordinator.status()
        if refresh_started or refresh_status["running"]:
            refresh_message = "iniciada coleta automatica de recuperacao"
        elif refresh_status["last_error"]:
            refresh_message = "ultima coleta automatica falhou; aguarde o intervalo de nova tentativa"
        else:
            refresh_message = "nova tentativa automatica sera feita em breve"
        mark_source(
            "Mercados Globais Cache",
            "stale",
            message=f"Snapshot central atrasado ({age_label}); {refresh_message}.",
            rows=rows,
            source="Supabase app_state",
        )
    data = _apply_lse_realtime_quotes(cached_data)
    try:
        hub = get_cryptodash_realtime_hub()
        hub.configure_group("global_markets", global_market_subscriptions())
        live_quotes = hub.latest_quotes()
        overlaid = apply_global_realtime_overlay(data, live_quotes)
        overlay_meta = (overlaid.get("metadata") or {}).get("realtime_overlay") or {}
        live_count = int(overlay_meta.get("quotes_updated") or 0)
        statuses = hub.statuses()
        now_ts = time.time()
        connected = sum(status.get("state") == "conectado" for status in statuses.values())
        recent_messages = sum(
            status.get("last_message_at") is not None
            and now_ts - float(status["last_message_at"]) <= 30
            for status in statuses.values()
        )
        errors = [
            str(status.get("error"))[:120]
            for status in statuses.values()
            if status.get("error")
        ]
        overlay_meta.update({
            "connections_connected": connected,
            "connections_with_recent_ticks": recent_messages,
            "connection_states": {key: value.get("state") for key, value in statuses.items()},
            "connection_error": errors[0] if errors else "",
            "hyperliquid_treasury_state": statuses.get("hyperliquid_para", {}).get("state", "aguardando"),
            "hyperliquid_treasury_error": statuses.get("hyperliquid_para", {}).get("error", ""),
        })
        if live_count:
            mark_source(
                "Exchange WebSocket",
                "ok",
                rows=live_count,
                message="Cotações ao vivo aplicadas; demais ativos seguem no snapshot/fallback.",
                source="Binance/OKX/BingX/Hyperliquid public WebSocket",
            )
        return overlaid
    except Exception as exc:
        mark_source(
            "Exchange WebSocket",
            "stale",
            message=f"Overlay ao vivo indisponível; mantendo snapshot e fallback: {str(exc)[:120]}",
            source="Binance/OKX/BingX/Hyperliquid public WebSocket",
        )
        return data


@st.fragment(run_every=5)
def render_live_market_context(title: str, instruments: tuple[tuple[str, tuple[str, ...], str], ...]):
    """Render current cross-asset quotes from the shared WebSocket overlay."""
    global_data = get_global_markets_data()
    if not isinstance(global_data, dict):
        return
    categories = global_data.get("categories", global_data)
    if not isinstance(categories, dict):
        categories = {}
    assets = [
        item
        for rows in categories.values() if isinstance(rows, list)
        for item in rows
        if isinstance(item, dict)
    ]

    def _age(item):
        try:
            return float(item.get("age_seconds"))
        except (TypeError, ValueError, OverflowError):
            return float("inf")

    matched = []
    for label, aliases, kind in instruments:
        wanted = {str(alias).strip().casefold() for alias in aliases}
        candidates = [
            item for item in assets
            if any(
                str(item.get(field) or "").strip().casefold() in wanted
                for field in ("symbol", "ticker", "name", "display_symbol")
            )
        ]
        if candidates:
            candidates.sort(key=lambda item: (not bool(item.get("is_realtime")), _age(item)))
            matched.append((label, kind, candidates[0]))

    live_count = sum(bool(item.get("is_realtime")) and _age(item) <= 20 for _, _, item in matched)
    st.markdown(f"#### {title}")
    st.caption(f"Fatores de mercado · WebSocket fresco {live_count}/{len(matched)} · leitura independente das séries oficiais")
    if not matched:
        st.info("Aguardando fatores de mercado no snapshot compartilhado.")
        return

    columns = st.columns(min(len(matched), 4))
    for index, (label, kind, item) in enumerate(matched):
        age = item.get("age_seconds")
        try:
            age = max(0, int(float(age))) if age is not None else None
        except (TypeError, ValueError, OverflowError):
            age = None
        live = bool(item.get("is_realtime")) and age is not None and age <= 20
        try:
            price = float(item.get("price"))
            if kind == "yield":
                value = f"{price:.3f}%"
            elif abs(price) < 10:
                value = f"{price:.4f}"
            else:
                value = f"{price:,.2f}"
        except (TypeError, ValueError):
            value = "—"
        change_bps = item.get("change_bps") if kind == "yield" else None
        change = None
        if change_bps is not None:
            try:
                change = f"{float(change_bps):+.1f} bps"
            except (TypeError, ValueError):
                change = None
        if change is None and item.get("change") is not None:
            try:
                change = f"{float(item['change']):+.2f}%"
            except (TypeError, ValueError):
                change = None
        with columns[index % len(columns)]:
            st.metric(label, value, change, help=str(item.get("mapping_note") or item.get("change_basis") or ""))
            source = str(item.get("source") or "Fonte não identificada")
            freshness = f"· {age}s" if live else "· sem tick WS fresco"
            st.caption(f"{source} {freshness}")


def _refresh_global_market_snapshot():
    """Recover missed scheduled collections without blocking a dashboard rerun."""
    from execution.market_data_engine import collect_and_publish_market_snapshot

    collect_and_publish_market_snapshot(supabase)
    fetch_app_state_cached.clear()

def _find_global_asset(global_data, names_or_symbols):
    if not isinstance(global_data, dict):
        return None
    categories = global_data.get("categories", global_data)
    if not isinstance(categories, dict):
        return None
    wanted = {str(value).upper() for value in names_or_symbols}
    for assets in categories.values():
        if not isinstance(assets, list):
            continue
        for item in assets:
            if not isinstance(item, dict):
                continue
            candidates = {
                str(item.get("symbol", "")).upper(),
                str(item.get("name", "")).upper(),
                str(item.get("source_symbol", "")).upper(),
                str(item.get("fallback_for", "")).upper(),
            }
            if candidates & wanted:
                return item
    return None

def build_di_brasil_regime(global_data):
    """Leitura deterministica da curva DI Futuro BR usando mercados_globais."""
    curve = extract_di_contracts(global_data)
    if not curve:
        return None

    values = {row["symbol"]: row["rate"] for row in curve}
    changes = {}
    labels = {}
    for row in curve:
        labels[row["symbol"]] = str(row.get("symbol") or "DI")
        try:
            changes[row["symbol"]] = float(row.get("change", 0) or 0)
        except (TypeError, ValueError):
            continue

    fresh_curve = [row for row in curve if row.get("market_status") == "fresh"]
    fresh_changes = []
    for row in fresh_curve:
        try:
            fresh_changes.append(float(row.get("change")))
        except (TypeError, ValueError):
            continue
    enough_fresh_data = len(fresh_curve) >= 3 and len(fresh_changes) >= 3
    references = di_curve_representatives(fresh_curve if enough_fresh_data else curve)
    front = references.get("front") or {}
    middle = references.get("middle") or {}
    back = references.get("long") or {}
    short_rate = front.get("rate")
    long_rate = back.get("rate")
    slope_bps = (long_rate - short_rate) * 100 if short_rate is not None and long_rate is not None else None

    avg_change = sum(fresh_changes) / len(fresh_changes) if enough_fresh_data else None
    sorted_changes = sorted(fresh_changes)
    median_change = (
        (sorted_changes[len(sorted_changes) // 2 - 1] + sorted_changes[len(sorted_changes) // 2]) / 2
        if len(sorted_changes) % 2 == 0 and sorted_changes
        else sorted_changes[len(sorted_changes) // 2] if sorted_changes else None
    ) if enough_fresh_data else None
    short_change = float(front.get("change", 0) or 0) if enough_fresh_data else None
    long_change = float(back.get("change", 0) or 0) if enough_fresh_data else None
    steepening = long_change - short_change if short_change is not None and long_change is not None else None

    if not enough_fresh_data:
        regime = "DI sem atualização recente"
        bias = f"{len(fresh_curve)} de {len(curve)} contratos com negócio nos últimos 30 minutos"
        color = "#94A3B8"
    elif median_change is None:
        regime = "DI sem variação disponível"
        bias = "há taxas, mas não há variação recente confiável para classificar o movimento"
        color = "#94A3B8"
    elif median_change >= 0.25 and steepening is not None and steepening >= 0.15:
        regime = "Bear Steepening BR"
        bias = "risco domestico/fiscal pressionando a ponta longa"
        color = "#FF4B4B"
    elif median_change >= 0.20:
        regime = "Curva DI abrindo"
        bias = "mercado exige premio maior de juros Brasil"
        color = "#FF9800"
    elif median_change <= -0.20 and steepening is not None and steepening <= -0.10:
        regime = "Bull Flattening BR"
        bias = "alivio de juros com ponta longa fechando mais"
        color = "#00FFA3"
    elif median_change <= -0.20:
        regime = "Curva DI fechando"
        bias = "alivio em juros domesticos"
        color = "#00FFA3"
    elif slope_bps is not None and slope_bps >= 65:
        regime = "Premio longo elevado"
        bias = "curva inclinada; atencao a fiscal, DXY e treasuries"
        color = "#FF9800"
    else:
        regime = "DI neutro"
        bias = "curva sem deslocamento direcional forte"
        color = "#94A3B8"

    us02y = _find_global_asset(global_data, ["US 02Y (YIELD)", "FRED:DGS2", "US02Y"])
    us10y = _find_global_asset(global_data, ["US 10Y (YIELD)", "^TNX", "US10Y"])
    dxy = _find_global_asset(global_data, ["DXY (DÓLAR INDEX)", "DX-Y.NYB", "DXY"])
    spreads = {}
    try:
        if enough_fresh_data and us02y and short_rate is not None:
            spreads["DI_SHORT_US02Y"] = (short_rate - float(us02y.get("price"))) * 100
    except Exception:
        pass
    try:
        if enough_fresh_data and us10y and long_rate is not None:
            spreads["DI_LONG_US10Y"] = (long_rate - float(us10y.get("price"))) * 100
    except Exception:
        pass

    return {
        "regime": regime,
        "bias": bias,
        "color": color,
        "values": values,
        "changes": changes,
        "labels": labels,
        "curve": curve,
        "front_symbol": front.get("symbol"),
        "middle_symbol": middle.get("symbol"),
        "long_symbol": back.get("symbol"),
        "front_rate": short_rate,
        "long_rate": long_rate,
        "contract_count": len(curve),
        "fresh_contract_count": len(fresh_curve),
        "data_state": "fresh" if enough_fresh_data else "stale_or_unknown",
        "slope_bps": slope_bps if enough_fresh_data else None,
        "avg_change": avg_change,
        "median_change": median_change,
        "steepening": steepening,
        "spreads": spreads,
        "dxy_change": dxy.get("change") if isinstance(dxy, dict) else None,
    }

def render_di_brasil_regime_panel(global_data=None, compact=False):
    global_data = global_data or get_global_markets_data()
    regime = build_di_brasil_regime(global_data)
    if not regime:
        st.info("Motor DI Brasil aguardando cotações de DI Futuro no mercados_globais.")
        return

    def fmt_bps(value):
        if value is None:
            return "---"
        return f"{value:+.0f} bps"

    def fmt_pct(value):
        try:
            return f"{float(value):.2f}%".replace(".", ",")
        except Exception:
            return "---"

    values = regime["values"]
    changes = regime["changes"]
    color = regime["color"]
    representatives = di_curve_representatives(regime.get("curve") or [])
    cards = []
    for role, label in (("front", "Curto"), ("middle", "Meio"), ("long", "Longo")):
        item = representatives.get(role)
        if not item:
            continue
        symbol = str(item.get("symbol"))
        value = values.get(symbol)
        change = changes.get(symbol)
        chg_color = "#00FFA3" if change is not None and change < 0 else "#FF4B4B" if change is not None and change > 0 else "#94A3B8"
        change_text = f"{change:+.2f}%" if change is not None and regime.get("data_state") == "fresh" else "horário indisponível/atrasado"
        cards.append(
            f'<div class="di-card"><span>{label} · {html.escape(symbol)}</span><b>{fmt_pct(value)}</b>'
            f'<em style="color:{chg_color};">{html.escape(change_text)}</em></div>'
        )

    spreads = regime.get("spreads", {})
    spread_text = []
    if spreads.get("DI_SHORT_US02Y") is not None:
        spread_text.append(f"DI curto-US02Y {fmt_bps(spreads['DI_SHORT_US02Y'])}")
    if spreads.get("DI_LONG_US10Y") is not None:
        spread_text.append(f"DI longo-US10Y {fmt_bps(spreads['DI_LONG_US10Y'])}")
    dxy_text = ""
    if regime.get("dxy_change") is not None:
        try:
            dxy_text = f" | DXY {float(regime.get('dxy_change')):+.2f}%"
        except Exception:
            dxy_text = ""
    max_width = "100%" if compact else "100%"
    di_html = f"""
<style>
.di-regime-wrap{{margin:10px 0 14px;padding:12px 14px;border:1px solid #243244;border-left:4px solid {color};border-radius:8px;background:#0B1220;max-width:{max_width};}}
.di-regime-head{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap;}}
.di-regime-title{{font-size:.72rem;color:#93C5FD;font-weight:950;letter-spacing:.08em;text-transform:uppercase;}}
.di-regime-main{{font-size:1.05rem;color:#F8FAFC;font-weight:950;margin-top:2px;}}
.di-regime-sub{{font-size:.74rem;color:#94A3B8;font-weight:800;margin-top:3px;}}
.di-card-grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:11px;}}
.di-card{{background:#0F172A;border:1px solid #1E293B;border-radius:7px;padding:8px 9px;min-width:0;}}
.di-card span{{display:block;color:#94A3B8;font-size:.64rem;font-weight:900;}}
.di-card b{{display:block;color:#F8FAFC;font-size:1.05rem;line-height:1.1;margin-top:2px;}}
.di-card em{{font-style:normal;font-size:.70rem;font-weight:950;}}
@media(max-width:800px){{.di-card-grid{{grid-template-columns:repeat(2,minmax(0,1fr));}}}}
</style>
<section class="di-regime-wrap">
<div class="di-regime-head">
<div>
<div class="di-regime-title">Motor DI Brasil</div>
<div class="di-regime-main" style="color:{color};">{html.escape(regime['regime'])}</div>
<div class="di-regime-sub">{html.escape(regime['bias'])}</div>
</div>
<div class="di-regime-sub" style="text-align:right;">
Inclinação longo-curto <b style="color:#E5E7EB;">{fmt_bps(regime.get('slope_bps'))}</b><br>
{regime.get('fresh_contract_count', 0)}/{regime.get('contract_count', 0)} contratos atualizados · corte 30 min<br>
{' | '.join(spread_text) or 'Spreads EUA aguardando dados'}{html.escape(dxy_text)}
</div>
</div>
<div class="di-card-grid">{''.join(cards)}</div>
</section>
"""
    st.markdown(di_html, unsafe_allow_html=True)

@st.cache_data(ttl=60, show_spinner=False)
def fetch_investing_calendar_live():
    from execution.fetch_calendar import _fetch_biquote_calendar, _fetch_investing_calendar
    from execution.summary_calendar import merge_summary_calendar_updates

    investing_events = []
    investing_error = ""
    try:
        investing_events = _fetch_investing_calendar() or []
        if investing_events:
            mark_source("Investing Calendar", "ok", message="Calendário Investing consultado.", rows=len(investing_events), source="Investing")
        else:
            investing_error = "Investing retornou calendário vazio."
    except Exception as exc:
        investing_error = str(exc)
        print(f"[WARN] Investing calendar unavailable: {exc}")

    if investing_error:
        mark_source("Investing Calendar", "error", message=investing_error, source="Investing")

    try:
        biquote_events = _fetch_biquote_calendar() or []
        if biquote_events:
            detail = "Complemento de realizado/consenso/anterior; fonte Investing indisponível." if investing_error else "Complemento de realizado/consenso/anterior."
            mark_source("Biquote Calendar", "ok", message=detail, rows=len(biquote_events), source="biquote")
        else:
            mark_source("Biquote Calendar", "error", message="biquote retornou calendário vazio.", source="biquote")
    except Exception as exc:
        biquote_events = []
        print(f"[WARN] biquote calendar unavailable: {exc}")
        mark_source("Biquote Calendar", "error", message=str(exc), source="biquote")

    live_events = investing_events or []
    if biquote_events:
        refreshed_at = datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds")
        live_events = merge_summary_calendar_updates(live_events, biquote_events, refreshed_at=refreshed_at)
    elif live_events:
        refreshed_at = datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds")
        live_events = merge_summary_calendar_updates([], live_events, refreshed_at=refreshed_at)
    return live_events or None


def _refresh_resumo_calendar_events(events):
    """Refresh calendar values from public feeds while retaining cached schedule rows."""
    live_events = fetch_investing_calendar_live() or []
    if not live_events:
        return events or []
    from execution.summary_calendar import (
        apply_summary_calendar_scenario_history,
        merge_summary_calendar_updates,
    )

    refreshed_at = next((
        str(event.get("summary_refreshed_at"))
        for event in live_events
        if isinstance(event, dict) and event.get("summary_refreshed_at")
    ), datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds"))
    refreshed = merge_summary_calendar_updates(events or [], live_events, refreshed_at=refreshed_at)
    history = st.session_state.get("resumo_calendar_scenario_history")
    if not isinstance(history, list):
        try:
            history = fetch_app_state_cached("summary_calendar_scenario_history")
        except Exception:
            history = None
        history = history if isinstance(history, list) else []
        st.session_state["resumo_calendar_scenario_history"] = history
    return apply_summary_calendar_scenario_history(refreshed, history)

def get_calendar_data():
    """Usa Supabase/cache primeiro para evitar spinner longo no boot."""
    cached_data = fetch_app_state_cached("calendario_economico")
    if cached_data:
        mark_source("Calendario Cache", "stale", message="Usando app_state/Supabase como fallback rapido.", rows=len(cached_data) if isinstance(cached_data, list) else None, source="Supabase app_state")
        return cached_data
    live_events = fetch_investing_calendar_live()
    if live_events:
        return live_events
    for path in [
        os.path.join(os.path.dirname(__file__), "calendario_economico.json"),
        os.path.join(os.path.dirname(__file__), "execution", "calendario_economico.json"),
    ]:
        try:
            if os.path.exists(path):
                import json as _json
                with open(path, "r", encoding="utf-8") as f:
                    local_events = _json.load(f)
                if local_events:
                    mark_source("Calendario Cache", "stale", message=f"Usando arquivo local {os.path.basename(path)}.", rows=len(local_events) if isinstance(local_events, list) else None, source="arquivo local")
                    return local_events
        except Exception as e:
            print(f"[WARN] Local calendar unavailable: {e}")
            mark_source("Calendario Cache", "error", message=str(e), source="arquivo local")
    mark_source("Calendario Cache", "error", message="Sem calendario em cache/local.", source="fallback")
    return None

class _NewsHTMLTextParser(HTMLParser):
    """Converte markup recebido das fontes em texto simples para os cards."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1
        elif not self._skip_depth and tag.lower() in {"br", "p", "div", "li"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
        elif not self._skip_depth and tag.lower() in {"p", "div", "li"}:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def _clean_news_text(value: Any) -> str:
    raw = html.unescape(str(value or ""))
    parser = _NewsHTMLTextParser()
    try:
        parser.feed(raw)
        cleaned = " ".join(parser.parts)
    except Exception:
        cleaned = re.sub(r"<[^>]*>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def _news_published_label(timestamp: Any) -> tuple[str, str]:
    try:
        stamp = float(timestamp or 0)
        if stamp <= 0:
            return "Horário indisponível", ""
        now = datetime.now(ZoneInfo("America/Sao_Paulo"))
        published = datetime.fromtimestamp(stamp, timezone.utc).astimezone(ZoneInfo("America/Sao_Paulo"))
        age_minutes = max(0, int((now - published).total_seconds() // 60))
        if published.date() == now.date():
            date_label = f"Hoje {published:%H:%M}"
        elif published.date() == (now - timedelta(days=1)).date():
            date_label = f"Ontem {published:%H:%M}"
        else:
            date_label = published.strftime("%d/%m %H:%M")
        if age_minutes < 2:
            age_label = "agora"
        elif age_minutes < 60:
            age_label = f"há {age_minutes} min"
        elif age_minutes < 24 * 60:
            age_label = f"há {age_minutes // 60} h"
        else:
            age_label = f"há {age_minutes // (24 * 60)} d"
        return date_label, age_label
    except (TypeError, ValueError, OverflowError):
        return "Horário indisponível", ""


@st.cache_data(ttl=30, show_spinner=False)
def load_bloomberg_news_feed(refresh_nonce: int = 0):
    """Monta o feed pesado com cache para evitar travamentos no rerender."""
    del refresh_nonce
    news_sources = []
    warnings = []
    news_list = fetch_app_state_cached("financial_juice_news") or []
    if news_list:
        news_sources.append("Historico Supabase")
        mark_source("Financial Juice Cache", "stale", message="Usando historico Supabase.", rows=len(news_list), source="Supabase app_state")

    market_feed = fetch_app_state_cached("market_news_feed") or {}
    market_items = market_feed.get("items", []) if isinstance(market_feed, dict) else []
    if isinstance(market_items, list):
        market_cutoff = datetime.now(timezone.utc).timestamp() - 7 * 24 * 3600
        fresh_market_items = []
        for item in market_items:
            try:
                if isinstance(item, dict) and float(item.get("timestamp") or 0) >= market_cutoff:
                    fresh_market_items.append(item)
            except (TypeError, ValueError):
                continue
        market_items = fresh_market_items
    if isinstance(market_items, list) and market_items:
        news_list.extend(market_items)
        news_sources.extend(market_feed.get("sources", []))
        for source_name, status in (market_feed.get("source_status") or {}).items():
            state = status.get("status", "stale")
            mark_source(
                source_name,
                state if state in {"ok", "stale", "error"} else "stale",
                message=status.get("message", "RSS via snapshot Supabase"),
                rows=status.get("items", 0),
                source="RSS / Supabase",
            )

    try:
        from execution.fetch_financial_juice import cached_financial_juice_news
        cached_news = cached_financial_juice_news(limit=10)
        if cached_news:
            news_list.extend(cached_news)
            news_sources.append("Historico local")
            mark_source("Financial Juice Cache", "stale", message="Usando historico local.", rows=len(cached_news), source="cache local")
    except Exception as e:
        warnings.append(f"Historico local indisponivel: {e}")

    try:
        from execution.fetch_financial_juice import fetch_financial_juice_news
        live_news = fetch_financial_juice_news(
            limit=35,
            min_network_interval=30,
            fast_mode=True,
            translate=False,
        )
        if live_news:
            news_list.extend(live_news)
            news_sources.append("Financial Juice RSS direto")
            mark_source("Financial Juice RSS", "ok", message="Feed RSS direto atualizado.", rows=len(live_news), source="Financial Juice")
        elif news_list:
            warnings.append("Buscando noticias novas; exibindo historico recente.")
            mark_source("Financial Juice RSS", "stale", message="Fonte ao vivo sem novas noticias; exibindo historico.", rows=len(news_list), source="Financial Juice/cache")
    except Exception as e:
        if news_list:
            warnings.append("Fonte ao vivo indisponivel; exibindo historico recente.")
            mark_source("Financial Juice RSS", "stale", message=f"Fonte ao vivo indisponivel: {e}", rows=len(news_list), source="Financial Juice/cache")
        else:
            warnings.append(f"Financial Juice direto indisponivel: {e}")
            mark_source("Financial Juice RSS", "error", message=str(e), source="Financial Juice")

    try:
        from execution.fetch_news_api import fetch_news_api_news
        news_api_items = fetch_news_api_news(limit=25, max_age_seconds=900)
        if news_api_items:
            news_list.extend(news_api_items)
            news_sources.append("News API")
            mark_source("News API", "ok", message="Fonte complementar carregada.", rows=len(news_api_items), source="News API")
    except Exception as e:
        warnings.append(f"News API indisponivel: {e}")
        mark_source("News API", "stale", message=str(e), source="News API")

    normalized_news = []
    for raw_item in news_list:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        title = _clean_news_text(item.get("title_en") or item.get("title") or item.get("title_pt"))
        summary = _clean_news_text(item.get("summary") or item.get("description"))
        if not title:
            continue
        item["title_en"] = title
        item["title"] = title
        item["summary"] = "" if summary == title else summary
        item["description"] = item["summary"]
        try:
            item["timestamp"] = float(item.get("timestamp") or 0)
        except (TypeError, ValueError):
            item["timestamp"] = 0.0
        normalized_news.append(item)

    # Processar primeiro as manchetes novas faz a deduplicacao manter o melhor registro.
    normalized_news.sort(key=lambda item: item.get("timestamp", 0), reverse=True)
    unique_news = []
    seen_links = set()
    seen_titles = []
    for item in normalized_news:
        title = item["title_en"]
        title_key = re.sub(r"[^\w]+", " ", title.casefold(), flags=re.UNICODE).strip()
        raw_link = str(item.get("link") or item.get("url") or "").strip()
        canonical_link = re.sub(r"^https?://(?:www\.)?", "", raw_link, flags=re.IGNORECASE).split("#", 1)[0].split("?", 1)[0].rstrip("/").lower()
        duplicate_index = None
        if canonical_link and canonical_link in seen_links:
            duplicate_index = next((i for i, existing in enumerate(unique_news) if existing.get("_canonical_link") == canonical_link), None)
        if duplicate_index is None and len(title_key) >= 36:
            for prior_key, prior_index in seen_titles:
                if title_key == prior_key or difflib.SequenceMatcher(None, title_key, prior_key).ratio() >= 0.91:
                    duplicate_index = prior_index
                    break

        source_names = item.get("sources") if isinstance(item.get("sources"), list) else []
        source_name = str(item.get("source") or "Fonte desconhecida").strip()
        source_names = list(dict.fromkeys([str(value).strip() for value in source_names if str(value).strip()] + ([source_name] if source_name else [])))
        if duplicate_index is not None:
            existing = unique_news[duplicate_index]
            existing["sources"] = list(dict.fromkeys((existing.get("sources") or []) + source_names))
            if len(item.get("summary") or "") > len(existing.get("summary") or ""):
                existing["summary"] = item["summary"]
                existing["description"] = item["summary"]
            continue

        item["sources"] = source_names
        item["_canonical_link"] = canonical_link
        unique_news.append(item)
        if canonical_link:
            seen_links.add(canonical_link)
        seen_titles.append((title_key, len(unique_news) - 1))
    if not unique_news:
        try:
            from execution.fetch_financial_juice import cached_financial_juice_news
            unique_news = cached_financial_juice_news(limit=10)
            if unique_news:
                cleaned_history = []
                for raw_item in unique_news:
                    if not isinstance(raw_item, dict):
                        continue
                    item = dict(raw_item)
                    title = _clean_news_text(item.get("title_en") or item.get("title") or item.get("title_pt"))
                    summary = _clean_news_text(item.get("summary") or item.get("description"))
                    if not title:
                        continue
                    item["title_en"] = title
                    item["title"] = title
                    item["summary"] = "" if summary == title else summary
                    item["description"] = item["summary"]
                    cleaned_history.append(item)
                unique_news = cleaned_history
                news_sources.append("Historico local")
                warnings.append("Aguardando noticias novas; exibindo ultimas 10 do historico.")
                mark_source("Financial Juice Cache", "stale", message="Aguardando noticias novas; exibindo historico local.", rows=len(unique_news), source="cache local")
        except Exception as e:
            warnings.append(f"Historico de noticias indisponivel: {e}")
            mark_source("Financial Juice Cache", "error", message=str(e), source="cache local")
    try:
        from execution.fetch_financial_juice import ensure_brazil_time
        for item in unique_news:
            ensure_brazil_time(item)
    except Exception as e:
        warnings.append(f"Normalizacao rapida indisponivel: {e}")

    return unique_news, news_sources, warnings, datetime.now().strftime("%H:%M:%S")


def news_ticker_impact(item):
    text = " ".join([
        str(item.get("title_en") or item.get("title") or item.get("title_pt") or ""),
        str(item.get("summary") or item.get("description") or ""),
        str(item.get("source") or ""),
    ]).lower()
    score = 0
    rules = [
        (5, ["fed", "fomc", "powell", "ecb", "boj", "boe", "copom", "bcb", "interest rate", "juros"]),
        (5, ["cpi", "pce", "ppi", "inflation", "inflacao", "inflação"]),
        (4, ["treasury", "treasuries", "yield", "yields", "dxy", "dollar", "oil", "crude", "brent", "wti"]),
        (4, ["payroll", "jobs", "jobless", "gdp", "retail sales", "pmi", "ism"]),
        (4, ["iran", "israel", "china", "russia", "war", "guerra", "sanctions", "attack", "ataque"]),
        (3, ["s&p", "nasdaq", "dow", "stocks", "futures", "bitcoin", "crypto", "ibovespa", "ewz"]),
    ]
    for weight, keywords in rules:
        if any(keyword in text for keyword in keywords):
            score += weight
    if any(word in text for word in ["breaking", "urgent", "alert", "unexpected", "surprise"]):
        score += 3
    if score >= 12:
        return "URGENTE", "#FF2D20", score
    if score >= 8:
        return "ALTO", "#FF4B4B", score
    if score >= 4:
        return "MEDIO", "#FF9800", score
    return "BAIXO", "#94A3B8", score


def render_high_impact_news_ticker():
    try:
        news_list, _, _, feed_loaded_at = load_bloomberg_news_feed(0)
    except Exception as e:
        print(f"[WARN] High impact news ticker unavailable: {e}")
        return
    if not news_list:
        return

    high_impact = []
    for item in news_list:
        label, color, score = news_ticker_impact(item)
        if label not in {"URGENTE", "ALTO"}:
            continue
        title = item.get("title_en") or item.get("title") or item.get("title_pt") or ""
        if not title:
            continue
        high_impact.append({
            "label": label,
            "color": color,
            "score": score,
            "title": html.escape(str(title)),
            "time": html.escape(str(item.get("published_str") or item.get("time") or "")),
        })
        if len(high_impact) >= 8:
            break

    if not high_impact:
        return

    ticker_items = []
    for item in high_impact:
        time_part = f"<span class='tts-news-time'>{item['time']}</span>" if item["time"] else ""
        ticker_items.append(
            f"<span class='tts-news-item'><span class='tts-news-badge' style='border-color:{item['color']}66;color:{item['color']};'>{item['label']}</span>{time_part}<span>{item['title']}</span></span>"
        )
    ticker_html = "<span class='tts-news-seq'>" + "<span class='tts-news-dot'>•</span>".join(ticker_items) + "</span>"
    st.markdown(
        f"""
        <style>
          .tts-news-ticker-wrap {{
            position: sticky;
            top: 0;
            z-index: 1000;
            margin: 0 0 10px;
            border: 1px solid rgba(255,75,75,.28);
            border-left: 4px solid #FF4B4B;
            border-radius: 8px;
            background: linear-gradient(90deg, rgba(17,24,39,.96), rgba(8,13,20,.96));
            box-shadow: 0 8px 20px rgba(0,0,0,.20);
            overflow: hidden;
          }}
          .tts-news-ticker-head {{
            display:flex;
            align-items:center;
            gap:8px;
            padding:7px 10px 0;
            color:#F8FAFC;
            font-size:.70rem;
            font-weight:950;
            letter-spacing:.06em;
            text-transform:uppercase;
          }}
          .tts-news-live {{
            width:7px;
            height:7px;
            border-radius:999px;
            background:#FF4B4B;
            box-shadow:0 0 11px rgba(255,75,75,.90);
          }}
          .tts-news-loaded {{
            margin-left:auto;
            color:#64748B;
            font-size:.62rem;
            font-weight:800;
          }}
          .tts-news-marquee {{
            white-space:nowrap;
            overflow:hidden;
            padding:7px 0 9px;
          }}
          .tts-news-track {{
            display:inline-block;
            min-width:100%;
            animation: tts-news-scroll 38s linear infinite;
          }}
          .tts-news-marquee:hover .tts-news-track {{
            animation-play-state: paused;
          }}
          .tts-news-item {{
            display:inline-flex;
            align-items:center;
            gap:8px;
            margin:0 18px;
            color:#E5E7EB;
            font-size:.78rem;
            font-weight:800;
          }}
          .tts-news-badge {{
            border:1px solid;
            border-radius:5px;
            padding:1px 5px;
            font-size:.62rem;
            font-weight:950;
          }}
          .tts-news-time {{
            color:#94A3B8;
            font-size:.68rem;
          }}
          .tts-news-dot {{
            color:#475569;
            font-weight:950;
          }}
          @keyframes tts-news-scroll {{
            0% {{ transform: translateX(12%); }}
            100% {{ transform: translateX(-100%); }}
          }}
        </style>
        <div class="tts-news-ticker-wrap">
          <div class="tts-news-ticker-head">
            <span class="tts-news-live"></span>
            <span>NEWS High Impact</span>
            <span class="tts-news-loaded">Atualizado {html.escape(str(feed_loaded_at))}</span>
          </div>
          <div class="tts-news-marquee">
            <div class="tts-news-track">{ticker_html}{ticker_html}</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


@st.cache_data(ttl=900, show_spinner=False)
def get_macro_news_hub_cached(schema_version="macro_news_hub_v1"):
    del schema_version
    from execution.news_macro_hub import build_macro_news_hub

    return build_macro_news_hub(limit=24)


@st.cache_data(ttl=900, show_spinner=False)
def get_macro_news_briefing_cached(items_json: str):
    from execution.news_macro_hub import generate_daily_macro_briefing

    return generate_daily_macro_briefing(json.loads(items_json))


@st.cache_data(max_entries=160, show_spinner=False)
def get_macro_news_art_cached(theme: str, item_id: str) -> bytes:
    from execution.macro_news_art import generate_macro_news_art

    return generate_macro_news_art(theme, item_id)


def render_macro_news_hub(*, show_briefing: bool = True, max_items: int = 12, height: int = 980):
    from execution.news_macro_hub import translate_macro_news_items

    try:
        hub = get_macro_news_hub_cached("macro_news_hub_v1")
    except Exception as e:
        st.warning(f"Hub de noticias macro indisponivel agora: {e}")
        return

    items = hub.get("items") or []
    if not items:
        st.info("Hub de noticias macro aguardando manchetes relevantes das fontes prioritarias.")
        return

    visible_items = translate_macro_news_items(items[:max(1, min(24, max_items))])
    if show_briefing:
        briefing_items = visible_items
        briefing_json = json.dumps(briefing_items, ensure_ascii=False, sort_keys=True)
        briefing_key = "local_v1|" + "|".join(str(item.get("id", "")) for item in briefing_items)
        left, right = st.columns([1, 3])
        with left:
            generate_briefing = st.button(
                "Gerar briefing do dia",
                key="macro_news_generate_daily_briefing",
                help="Gera resumo e interpretação locais, sem depender de API de IA.",
                use_container_width=True,
            )
        with right:
            st.caption("Resumo do trecho publicado pela fonte e leitura macro local. Sem chamada a IA externa; canais de mercado são hipóteses, não recomendação de operação.")

        if generate_briefing:
            try:
                st.session_state["macro_news_briefing"] = get_macro_news_briefing_cached(briefing_json)
                st.session_state["macro_news_briefing_key"] = briefing_key
            except Exception as e:
                st.warning(f"Nao foi possivel gerar o briefing: {sanitize_text(str(e))}")

        briefing = st.session_state.get("macro_news_briefing")
        if briefing and st.session_state.get("macro_news_briefing_key") == briefing_key:
            st.markdown("#### Principais notícias do dia")
            st.caption(f"Gerado em {briefing.get('generated_at', '---')} · {briefing.get('model', 'Local')} · sem chamada externa")
            for story in briefing.get("stories", []):
                with st.container():
                    st.text(f"{story.get('headline', '')} · Confiança {story.get('confidence', 'Baixa')}")
                    if story.get("primary_confirmation"):
                        st.caption("Há fonte primária/oficial entre as referências coletadas.")
                    else:
                        st.caption("Sem confirmação primária/oficial nesta amostra de fontes.")
                    st.markdown("**Resumo factual**")
                    st.text(str(story.get("summary", "")))
                    st.markdown("**Interpretação**")
                    st.text(str(story.get("interpretation", "")))
                    channels = story.get("market_channels") or []
                    if channels:
                        st.markdown("**Possíveis canais de mercado**")
                        st.text(" · ".join(str(value) for value in channels))
                        st.caption("Canais hipotéticos; a reação dos preços não foi verificada por esta análise.")
                    if story.get("limitation"):
                        st.text("Limite da evidência: " + str(story["limitation"]))
                    source_links = []
                    for item in briefing_items:
                        if item.get("id") in story.get("source_ids", []):
                            url = safe_external_url(item.get("link"))
                            label = sanitize_text(f"{item.get('source', 'Fonte')} · {item.get('published_str', '')}")
                            source_links.append(f"<a href=\"{url}\" target=\"_blank\" rel=\"noopener noreferrer\">{label}</a>")
                    if source_links:
                        st.markdown("Fontes: " + " · ".join(source_links), unsafe_allow_html=True)
            st.divider()

    def chip_list(values):
        return "".join(f"<span class='mnh-chip'>{sanitize_text(str(value))}</span>" for value in values[:4])

    def theme_for(item):
        themes = set(item.get("themes") or [])
        if "Política" in themes or "Brasil" in themes:
            return "Brasil"
        if "Fed/Juros EUA" in themes:
            return "Juros & Fed"
        if "Geopolítica" in themes:
            return "Geopolítica"
        if "Petróleo/Energia" in themes:
            return "Energia & commodities"
        if "China" in themes:
            return "China & comércio"
        if "Cripto" in themes:
            return "Cripto"
        if "Inflação" in themes or "Atividade" in themes:
            return "Inflação & atividade"
        if "Crédito" in themes:
            return "Crédito & risco"
        if "S&P/Nasdaq" in (item.get("assets") or []):
            return "Bolsas & tecnologia"
        return "Panorama macro"

    grouped = {}
    for item in visible_items:
        grouped.setdefault(theme_for(item), []).append(item)

    sections = []
    for theme, stories in grouped.items():
        story_cards = []
        for item in stories:
            impact = sanitize_text(str(item.get("impact", "BAIXO")))
            impact_class = "high" if impact == "ALTO" else ("medium" if impact == "MEDIO" else "low")
            link = safe_external_url(item.get("link"))
            title = sanitize_text(str(item.get("title", "")))
            translated_title = sanitize_text(str(item.get("title_pt") or item.get("title", "")))
            summary = sanitize_text(str(item.get("summary_pt") or item.get("summary", "")))
            source = sanitize_text(str(item.get("source", "")))
            published = sanitize_text(str(item.get("published_str", "")))
            bias = sanitize_text(str(item.get("bias", "Neutro")))
            score = sanitize_text(str(item.get("score", "")))
            themes = chip_list(item.get("themes") or [])
            assets = chip_list(item.get("assets") or [])
            art = base64.b64encode(get_macro_news_art_cached(theme, str(item.get("id", title)))).decode("ascii")
            breaking = "<span class='mnh-breaking'>URGENTE</span>" if item.get("breaking") else ""
            original_title = f"<div class='mnh-original'>Original: {title}</div>" if title and title != translated_title else ""
            translation_label = "PT-BR" if item.get("translation_ok") else "PT-BR · original mantido se falhou"
            story_cards.append(f"""
                <a class="mnh-card {impact_class}" href="{link}" target="_blank" rel="noopener noreferrer">
                  <img class="mnh-art" src="data:image/png;base64,{art}" alt="Ilustração editorial sobre {sanitize_text(theme)}" loading="lazy">
                  <div class="mnh-card-body">
                    <div class="mnh-top"><span>{breaking}<span class="mnh-impact">{impact}</span></span><span class="mnh-source">{source} · {published}</span></div>
                    <div class="mnh-title">{translated_title}</div>
                    {original_title}
                    <div class="mnh-summary">{summary}</div>
                    <div class="mnh-row"><b>{translation_label}</b> · <b>Viés:</b> {bias} <b>Score:</b> {score}</div>
                    <div class="mnh-tags">{themes}{assets}</div>
                  </div>
                </a>
            """)
        sections.append(f"""
          <section class="mnh-topic">
            <div class="mnh-topic-head"><span class="mnh-topic-mark"></span><h4>{sanitize_text(theme)}</h4><span class="mnh-topic-count">{len(stories)} manchete{'s' if len(stories) != 1 else ''}</span></div>
            <div class="mnh-topic-grid">{''.join(story_cards)}</div>
          </section>
        """)

    counts = hub.get("counts") or {}
    performance = hub.get("performance_ms") or {}
    try:
        fetch_seconds = max(0, int(performance.get("fetch", 0))) / 1000
        fetch_label = f" · coleta {fetch_seconds:.1f}s" if fetch_seconds else ""
    except (TypeError, ValueError):
        fetch_label = ""
    style = """
    <style>
      .mnh-wrap{background:#171411;border:1px solid #41372d;padding:16px;margin:14px 0 18px;color:#f4efe3;font-family:Arial,sans-serif;}
      .mnh-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:18px;padding-bottom:12px;border-bottom:1px solid #514336;}
      .mnh-head h3{margin:0;color:#fff8e8;font-size:1.12rem;font-weight:900;}
      .mnh-meta{color:#b4aa9a;font-size:.72rem;font-weight:700;}
      .mnh-board{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:15px;align-items:start;}
      .mnh-column{display:grid;gap:18px;min-width:0;}
      .mnh-topic{min-width:0;}
      .mnh-topic-head{display:flex;align-items:center;gap:8px;margin:0 0 10px;padding-bottom:7px;border-bottom:1px solid #66523d;}
      .mnh-topic-head h4{margin:0;color:#fff3d8;font-size:.86rem;text-transform:uppercase;font-weight:900;}
      .mnh-topic-mark{width:5px;height:22px;background:#e3b85f;flex:none;}
      .mnh-topic-count{margin-left:auto;color:#b4aa9a;font-size:.65rem;white-space:nowrap;}
      .mnh-topic-grid{display:grid;grid-template-columns:1fr;gap:10px;}
      .mnh-card{display:block;min-width:0;overflow:hidden;background:#f1ead9;border:1px solid #d4c7ad;color:#24201b;text-decoration:none;box-shadow:0 3px 9px #0006;}
      .mnh-art{display:block;width:100%;height:150px;object-fit:cover;background:#17212a;border-bottom:1px solid #d4c7ad;}
      .mnh-card-body{padding:10px 11px 12px;}
      .mnh-top{display:flex;justify-content:space-between;gap:7px;align-items:center;margin-bottom:7px;}
      .mnh-impact{font-size:.62rem;font-weight:900;color:#fff;background:#334155;padding:3px 6px;}
      .mnh-breaking{display:inline-block;margin-right:5px;font-size:.6rem;font-weight:900;color:#fff;background:#b4232c;padding:3px 5px;}
      .mnh-card.high .mnh-impact{background:#a52b31;}.mnh-card.medium .mnh-impact{background:#a56818;}.mnh-card.low .mnh-impact{background:#356e78;}
      .mnh-source{color:#71675a;font-size:.62rem;font-weight:700;text-align:right;}
      .mnh-title{font-family:Georgia,serif;font-size:1rem;font-weight:800;line-height:1.24;color:#201d19;margin-bottom:7px;}
      .mnh-original{font-size:.65rem;line-height:1.3;color:#786f62;margin:-2px 0 7px;font-style:italic;}
      .mnh-summary{font-family:Georgia,serif;color:#5c554b;font-size:.76rem;line-height:1.35;margin-bottom:8px;}
      .mnh-row{font-size:.68rem;color:#494239;margin-bottom:8px;}.mnh-row b{color:#29251f;}
      .mnh-tags{display:flex;gap:5px;flex-wrap:wrap;}
      .mnh-chip{border:1px solid #c9bea9;background:#e7decc;color:#544a3b;padding:3px 6px;font-size:.6rem;font-weight:800;}
      .mnh-card:hover{transform:translateY(-2px);box-shadow:0 7px 14px #0008;}
      @media(max-width:1050px){.mnh-board{grid-template-columns:repeat(2,minmax(0,1fr));}}
      @media(max-width:680px){.mnh-wrap{padding:10px}.mnh-board{grid-template-columns:1fr}.mnh-art{height:170px}.mnh-card{display:grid;grid-template-columns:38% 1fr}.mnh-art{height:100%;min-height:170px;border-bottom:0;border-right:1px solid #d4c7ad}.mnh-card-body{padding:9px}.mnh-title{font-size:.91rem}}
    </style>
    """
    columns = [[], [], []]
    for index, section in enumerate(sections):
        columns[index % len(columns)].append(section)
    board = "".join(f"<div class='mnh-column'>{''.join(column)}</div>" for column in columns)
    markup = f"""
    <div class="mnh-wrap">
      <div class="mnh-head">
        <div><h3>Mural Macro</h3><div class="mnh-meta">Manchetes por tema · capas leves em cache · atualizado {sanitize_text(str(hub.get('updated_at', '---')))}{' · cache' if hub.get('stale') else ''}{fetch_label}</div></div>
        <div class="mnh-meta">ALTO {counts.get('alto', 0)} · MÉDIO {counts.get('medio', 0)} · BAIXO {counts.get('baixo', 0)}</div>
      </div>
      <div class="mnh-board">{board}</div>
    </div>
    """
    components.html(style + markup, height=height, scrolling=True)


def _render_bloomberg_news_feed_content(compact: bool = False):
    """Atualiza somente o feed de noticias, sem redesenhar o terminal inteiro."""
    if "bb_translate_news_fast" not in st.session_state:
        st.session_state.bb_translate_news_fast = False
    if "bb_translation_cache" not in st.session_state:
        st.session_state.bb_translation_cache = {}
    if "bb_news_history" not in st.session_state:
        st.session_state.bb_news_history = []

    def esc(value) -> str:
        return html.escape(str(value or ""), quote=True)

    def translate_news_item(item: dict) -> dict:
        translated_item = dict(item)
        title_original = item.get("title_en") or item.get("title") or item.get("title_pt") or ""
        summary_original = item.get("summary") or item.get("description") or ""
        try:
            from execution.fetch_financial_juice import translate_text_google
            cache = st.session_state.bb_translation_cache
            if title_original:
                title_key = f"title::{title_original}"
                if title_key not in cache:
                    cache[title_key] = translate_text_google(title_original)
                translated_item["title_pt"] = cache[title_key]
            if summary_original and summary_original != title_original:
                summary_key = f"summary::{summary_original}"
                if summary_key not in cache:
                    cache[summary_key] = translate_text_google(summary_original)
                translated_item["summary_pt"] = cache[summary_key]
            elif title_original:
                translated_item["summary_pt"] = translated_item.get("title_pt", "")
        except Exception:
            try:
                from execution.fetch_financial_juice import ensure_portuguese_fields
                ensure_portuguese_fields(translated_item)
            except Exception:
                pass
        return translated_item

    def news_title(item, translated: bool | None = None) -> str:
        if translated is None:
            translated = bool(st.session_state.get("bb_translate_news_fast", False))
        if translated:
            return item.get("title_pt") or item.get("title_en") or item.get("title") or "---"
        return item.get("title_en") or item.get("title") or item.get("title_pt") or "---"

    def news_summary(item, translated: bool | None = None) -> str:
        if translated is None:
            translated = bool(st.session_state.get("bb_translate_news_fast", False))
        if translated:
            summary = item.get("summary_pt") or item.get("summary") or item.get("description") or ""
        else:
            summary = item.get("summary") or item.get("description") or ""
        title = news_title(item, translated=translated)
        if summary == title:
            return ""
        return summary

    def news_original_text(item) -> str:
        summary = item.get("summary") or item.get("description") or ""
        title = item.get("title_en") or item.get("title") or item.get("title_pt") or ""
        return f"{title} {summary}".lower()

    def normalize_name(value: str) -> str:
        normalized = unicodedata.normalize("NFKD", str(value or ""))
        return "".join(char for char in normalized if not unicodedata.combining(char)).casefold()

    monitored_groups = {
        "Brasil": {
            "Lula": ("Lula", "Luiz Inacio Lula da Silva"),
            "Haddad": ("Haddad", "Fernando Haddad"),
            "Galipolo": ("Galipolo", "Gabriel Galipolo"),
            "Tebet": ("Tebet", "Simone Tebet"),
            "Lira": ("Lira", "Arthur Lira"),
            "Pacheco": ("Pacheco", "Rodrigo Pacheco"),
            "Bolsonaro": ("Bolsonaro", "Jair Bolsonaro"),
        },
        "EUA": {
            "Trump": ("Trump", "Donald Trump"),
            "Powell": ("Powell", "Jerome Powell"),
            "Bessent": ("Bessent", "Scott Bessent"),
            "Yellen": ("Yellen", "Janet Yellen"),
        },
        "Europa": {
            "Lagarde": ("Lagarde", "Christine Lagarde"),
            "Macron": ("Macron", "Emmanuel Macron"),
            "Draghi": ("Draghi", "Mario Draghi"),
            "Scholz": ("Scholz", "Olaf Scholz"),
        },
        "Asia": {"Xi Jinping": ("Xi Jinping",)},
        "América Latina": {"Milei": ("Milei", "Javier Milei")},
        "Outros": {"Xi": ("Xi",)},
    }

    def monitored_leader_matches(item, selected_names: set[str]) -> list[str]:
        searchable = normalize_name(news_original_text(item))
        matches = []
        for group in monitored_groups.values():
            for display_name, aliases in group.items():
                if display_name not in selected_names:
                    continue
                if any(normalize_name(alias) in searchable for alias in aliases):
                    matches.append(display_name)
        # Xi Jinping also matches the shorter Xi alias; report the specific name once.
        if "Xi Jinping" in matches and "Xi" in matches:
            matches.remove("Xi")
        return matches

    def infer_tags(item) -> list[str]:
        text = news_original_text(item)
        rules = [
            ("Fed", ["fed", "fomc", "powell"]),
            ("Inflacao", ["inflacao", "inflação", "inflation", "cpi", "pce"]),
            ("Treasuries", ["treasury", "treasuries", "yield", "yields", "titulos", "títulos"]),
            ("USD", ["dolar", "dólar", "dollar", "usd", "dxy"]),
            ("Energia", ["petroleo", "petróleo", "oil", "crude", "brent", "wti"]),
            ("Geopolitica", ["ira", "irã", "iran", "israel", "ataque", "war", "guerra"]),
            ("China", ["china", "pboc", "yuan"]),
            ("Brasil", ["brasil", "bcb", "copom", "real", "ibovespa"]),
        ]
        tags = [label for label, needles in rules if any(needle in text for needle in needles)]
        return tags[:4] or ["Macro"]

    def market_impact(item):
        text = news_original_text(item)
        source = str(item.get("source", "")).lower()
        score = 0
        reasons = []
        rules = [
            (5, "Banco Central", ["fed", "fomc", "powell", "ecb", "bce", "boj", "boe", "copom", "bcb", "juros", "interest rate"]),
            (5, "Inflacao", ["cpi", "pce", "ppi", "inflacao", "inflação", "inflation", "core prices"]),
            (4, "Treasuries", ["treasury", "treasuries", "yield", "yields", "titulos", "títulos", "rendimentos"]),
            (4, "USD", ["dolar", "dólar", "dollar", "usd", "dxy", "forex", "cambio", "câmbio"]),
            (4, "Energia", ["petroleo", "petróleo", "oil", "crude", "brent", "wti", "opep", "opec"]),
            (4, "Geopolitica", ["ira", "irã", "iran", "israel", "china", "russia", "rússia", "guerra", "war", "ataque", "sanctions", "sanções"]),
            (4, "Dados Macro", ["payroll", "emprego", "jobs", "jobless", "gdp", "pib", "retail sales", "pmi", "ism"]),
            (3, "Bolsas", ["s&p", "nasdaq", "dow", "stocks", "acoes", "ações", "indices", "índices", "futuros"]),
            (3, "Emergentes", ["brazil", "brasil", "real", "ibovespa", "ewz", "eem", "china", "yuan"]),
        ]
        for weight, label, keywords in rules:
            if any(keyword in text for keyword in keywords):
                score += weight
                reasons.append(label)
        if any(word in text for word in ["breaking", "urgente", "alerta", "unexpected", "surpresa", "beats estimates", "misses estimates", "above expectations", "below expectations", "acima do esperado", "abaixo do esperado"]):
            score += 3
            reasons.append("Surpresa")
        if any(name in source for name in ["financial", "reuters", "bloomberg", "cnbc"]):
            score += 1

        unique_reasons = []
        for reason in reasons:
            if reason not in unique_reasons:
                unique_reasons.append(reason)
        if score >= 12:
            return "critical", "URGENTE", unique_reasons[:4]
        if score >= 8:
            return "high", "ALTO IMPACTO", unique_reasons[:3]
        if score >= 4:
            return "medium", "IMPACTO MEDIO", unique_reasons[:3]
        return "low", "BAIXO IMPACTO", unique_reasons[:2]

    if compact:
        st.markdown("#### Feed de Notícias em Tempo Real")
    else:
        st.caption("Somente este feed atualiza a cada 30s. O restante do terminal permanece estavel.")
    refresh_col, translate_col = st.columns([1, 1])
    with refresh_col:
        if st.button("Atualizar feed agora", use_container_width=True, key="bb_refresh_news_fast"):
            load_bloomberg_news_feed.clear()
    with translate_col:
        translate_label = "Ver em ingles" if st.session_state.bb_translate_news_fast else "Traduzir noticias"
        if st.button(translate_label, use_container_width=True, key="bb_translate_news_button_fast"):
            st.session_state.bb_translate_news_fast = not st.session_state.bb_translate_news_fast

    filter_term = st.text_input(
        "Filtrar noticias",
        placeholder="Digite Fed, dolar, petroleo, Brasil...",
        label_visibility="collapsed",
        key="bb_news_filter_fast",
    ).strip()

    selected_leaders = set()
    with st.expander("Discursos · Líderes monitorados", expanded=not compact):
        leader_columns = st.columns(2)
        for index, (region, leaders) in enumerate(monitored_groups.items()):
            options = list(leaders)
            state_key = f"bb_monitored_leaders_{normalize_name(region).replace(' ', '_')}"
            if state_key not in st.session_state:
                st.session_state[state_key] = options.copy()
            with leader_columns[index % 2]:
                st.markdown(f"**{region.upper()}**")
                selected = st.multiselect(
                    f"Líderes · {region}",
                    options=options,
                    key=state_key,
                    label_visibility="collapsed",
                    placeholder="Selecionar líderes",
                )
                selected_leaders.update(selected)
        monitor_only = st.checkbox(
            "Somente notícias de líderes monitorados",
            key="bb_monitored_only_fast",
        )

    news_list, news_sources, news_warnings, feed_loaded_at = load_bloomberg_news_feed(0)
    if news_list:
        st.session_state.bb_news_history = news_list[:10]
    elif st.session_state.bb_news_history:
        news_list = st.session_state.bb_news_history
        news_warnings = ["Fonte ao vivo carregando; exibindo historico da sessao."]
    for warning in news_warnings[:2]:
        st.warning(warning)
    if news_list:
        st.session_state.bb_last_news_history = news_list[:10]
    elif st.session_state.get("bb_last_news_history"):
        news_list = st.session_state.bb_last_news_history
        news_sources = ["Historico da sessao"]
        feed_loaded_at = "historico"
    if not news_list:
        st.info("Carregando noticias novas. Assim que houver historico, as ultimas 10 permanecem visiveis aqui.")
        return

    if filter_term:
        term = filter_term.lower()
        filtered_news = [
            item for item in news_list
            if term in news_title(item).lower()
            or term in news_summary(item).lower()
        ]
    else:
        filtered_news = news_list

    leader_match_by_item = {
        id(item): monitored_leader_matches(item, selected_leaders)
        for item in filtered_news
    }
    if monitor_only:
        filtered_news = [item for item in filtered_news if leader_match_by_item.get(id(item))]

    impact_order = {"critical": 3, "high": 2, "medium": 1, "low": 0}
    ranking_now = datetime.now(timezone.utc).timestamp()

    def relevance_score(item):
        age_hours = max(0.0, (ranking_now - float(item.get("timestamp") or 0)) / 3600)
        freshness = 80 * math.exp(-age_hours / 4)
        impact = impact_order.get(market_impact(item)[0], 0) * 7
        return freshness + impact

    filtered_news = sorted(
        filtered_news,
        key=lambda item: (
            -relevance_score(item),
            -(item.get("timestamp") or 0),
        ),
    )

    if not filtered_news:
        st.info("Nenhuma manchete correspondente encontrada.")
        return

    translate_enabled = bool(st.session_state.get("bb_translate_news_fast", False))
    visible_news = filtered_news[:12 if compact else 45]
    if translate_enabled:
        with st.spinner("Traduzindo feed para portugues do Brasil..."):
            visible_news = [translate_news_item(item) for item in visible_news]

    cards = []
    for idx, item in enumerate(visible_news):
        is_featured = idx == 0
        impact_level, impact_label, impact_reasons = market_impact(item)
        title = esc(news_title(item))
        summary_raw = news_summary(item)
        summary = esc(summary_raw)
        published_label, age_label = _news_published_label(item.get("timestamp"))
        published = esc(published_label)
        age_html = f'<span class="bb-news-age">{esc(age_label)}</span>' if age_label else ""
        sources = item.get("sources") or [item.get("source", "Financial Juice")]
        source_names = list(dict.fromkeys(str(value) for value in sources if value))
        source = esc(" + ".join(source_names))
        link = safe_external_url(item.get("link"))
        icon_text = esc("FJ" if source_names and source_names[0] == "Financial Juice" else (source_names[0][:2].upper() if source_names else "NW"))
        tags_html = "".join(f'<span class="bb-news-tag">{esc(tag)}</span>' for tag in infer_tags(item))
        impact_badge = (
            f'<span class="bb-impact-badge {impact_level}">{esc(impact_label)}</span>'
            if impact_label
            else ""
        )
        reason_tags = "".join(f'<span class="bb-news-tag">{esc(reason)}</span>' for reason in impact_reasons)
        featured_class = " bb-featured" if is_featured else ""
        impact_class = f" bb-impact-{impact_level}" if impact_level in ["critical", "high", "medium"] else ""
        leader_matches = leader_match_by_item.get(id(item), [])
        monitored_class = " bb-monitored" if leader_matches else ""
        leader_badge = (
            f'<span class="bb-watch-badge">LÍDER · {esc(", ".join(leader_matches))}</span>'
            if leader_matches
            else ""
        )
        close_html = ""
        summary_html = (
            f'<div class="bb-news-summary">{summary}</div>'
            if summary and summary != title
            else ""
        )
        cards.append(
            f'<div class="bb-news-card{featured_class}{impact_class}{monitored_class}">'
            f'{close_html}'
            f'<div class="bb-news-rail"></div>'
            f'<div class="bb-news-icon">{icon_text}</div>'
            f'<div class="bb-news-content">'
            f'<div class="bb-news-title">{title}</div>'
            f'{summary_html}'
            f'<div class="bb-news-meta">'
            f'<span>{published}</span>{age_html}<span>{source}</span>{impact_badge}{leader_badge}{reason_tags}{tags_html}'
            f'</div>'
            f'</div>'
            f'<a class="bb-news-link" href="{link}" target="_blank" rel="noopener noreferrer">↗</a>'
            f'</div>'
        )

    feed_header = (
        f'<div class="bb-feed-header">'
        f'<span>Feed de Noticias em Tempo Real</span>'
        f'<span class="bb-live-pill"><span class="bb-status-led"></span>Atualiza 30s - {esc(" + ".join(news_sources) or "Fontes")} - {len(filtered_news)} noticias - {"PT-BR" if translate_enabled else "EN"}</span>'
        f'</div>'
    )
    feed_scope_class = "tg-bloomberg-feed" if compact else ""
    st.markdown(f'<div class="{feed_scope_class}"><div class="bb-news-feed">{feed_header}{"".join(cards)}</div></div>', unsafe_allow_html=True)
    status_scope_open = f'<div class="{feed_scope_class}">' if compact else ""
    status_scope_close = "</div>" if compact else ""
    st.markdown(f"""
    {status_scope_open}
    <div class="bb-status-footer">
        <div>
            <span class="bb-status-led"></span>
            <span style="color: #00FFA3; font-weight: bold;">LIVE FEED</span>
            &nbsp;|&nbsp; {'Traducao manual ativada nos cards visiveis' if translate_enabled else 'Feed em ingles, sem traducao, atualiza a cada 30s'}
            &nbsp;|&nbsp; Origem: {esc(" + ".join(news_sources) or "Fontes")}
        </div>
        <div>
            Ultimo Refresh: {feed_loaded_at}
            &nbsp;|&nbsp; Fonte critica: Financial Juice RSS + cache Supabase
        </div>
    </div>
    {status_scope_close}
    """, unsafe_allow_html=True)


@st.fragment(run_every=30)
def render_bloomberg_news_feed_fragment(compact: bool = False):
    _render_bloomberg_news_feed_content(compact=compact)

def fetch_app_state_with_time(key: str):
    if key not in APP_STATE_ALLOWED_KEYS:
        print(f"[SECURITY] app_state timed read blocked for unexpected key: {key}")
        return None, "Bloqueado", None
    """Busca dados no Supabase e retorna uma tupla (valor, data_atualizacao_formatada_local, dt_utc)."""
    if not supabase: return None, "Sem conexão", None
    try:
        response = supabase.table("app_state").select("value, updated_at").eq("key", key).execute()
        if response.data and len(response.data) > 0:
            val = response.data[0]["value"]
            upd_raw = response.data[0].get("updated_at")
            if upd_raw:
                try:
                    s = upd_raw.replace("Z", "+00:00")
                    dt_utc = datetime.fromisoformat(s)
                    tz_br = timezone(timedelta(hours=-3))
                    dt_local = dt_utc.astimezone(tz_br)
                    return val, dt_local.strftime("%d/%m/%Y %H:%M:%S"), dt_utc
                except Exception as ex:
                    print(f"Erro formatar data {upd_raw}: {ex}")
                    return val, str(upd_raw), None
            return val, "---", None
    except Exception as e:
        print(f"[ERROR] Fetch {key} with time: {e}")
    return None, "Erro", None

def save_credentials(creds):
    print("[SECURITY] save_credentials bloqueado: nao grave credenciais em app_state.")
    return None

# ── Persistência de Trades Manuais ─────────────────────────────────────────
_TRADES_KEY  = "risk_manual_trades"
_TRADES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".tmp", "manual_trades.json")

def load_manual_trades() -> list:
    """Carrega trades do Supabase; usa cache local como fallback."""
    # Tenta Supabase primeiro
    if supabase:
        try:
            resp = supabase.table("app_state").select("value").eq("key", _TRADES_KEY).execute()
            if resp.data and len(resp.data) > 0:
                val = resp.data[0]["value"]
                if isinstance(val, list):
                    return val
                if isinstance(val, str):
                    import json as _json
                    return _json.loads(val)
        except Exception as e:
            print(f"[WARN] load_manual_trades supabase: {e}")
    # Fallback local
    try:
        if os.path.exists(_TRADES_FILE):
            import json as _json
            with open(_TRADES_FILE, "r", encoding="utf-8") as f:
                return _json.load(f)
    except Exception as e:
        print(f"[WARN] load_manual_trades local: {e}")
    return []

def save_manual_trades(trades: list):
    """Salva trades no Supabase e em cache local (.tmp/manual_trades.json)."""
    import json as _json
    # Salva local (backup)
    try:
        os.makedirs(os.path.dirname(_TRADES_FILE), exist_ok=True)
        with open(_TRADES_FILE, "w", encoding="utf-8") as f:
            _json.dump(trades, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WARN] save_manual_trades local: {e}")
    # Salva Supabase
    if supabase:
        ok, warning = sync_app_state_value(_TRADES_KEY, trades)
        if not ok and warning:
            print(f"[WARN] save_manual_trades supabase: {warning}")

def sanitize_text(text):
    """Proteção básica contra injeção de scripts."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    text = text.replace("javascript:", "")
    return html.escape(text, quote=False)

def clean_val(val):
    """Limpa strings com formatações variadas de milhar/decimal para float robusto."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    s = s.replace(" ", "")
    if "." in s and "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif "." in s:
        parts = s.split(".")
        if len(parts) == 2 and len(parts[1]) == 3:
            s = s.replace(".", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) == 3:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        return float(s)
    except:
        return 0.0



# ── Estilo Global ───────────────────────────────────────────────────────────
st.markdown("""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Roboto+Mono:wght@400;700&family=Inter:wght@400;700&display=swap');
    
    html, body, [class*="css"] { font-family: 'Roboto Mono', monospace; background-color: #050505; color: #E0E0E0; }
    
    /* Price Cards */
    .main-card { background: #111111; border-left: 5px solid #FF9800; padding: 20px; border-radius: 5px; box-shadow: 0 4px 15px rgba(0,0,0,0.5); margin-bottom: 20px; }
    .price-large { font-size: 3.2rem; font-weight: bold; color: #FFFFFF; line-height: 1; }
    .label-small { font-size: 0.75rem; color: #888; text-transform: uppercase; margin-bottom: 5px; }
    
    /* Semáforo */
    .status-box { padding: 12px; border-radius: 4px; text-align: center; font-weight: bold; background: #1A1A1A; border: 1px solid #333; font-size: 0.85rem; }
    
    /* Escada Moderna */
    .ladder-container { background: #0A0A0A; border: 1px solid #222; border-radius: 4px; overflow: hidden; margin-top: 15px; font-size: 0.85rem; }
    .ladder-row { display: grid; grid-template-columns: 1fr 1.5fr 1fr 1.5fr; padding: 6px 12px; border-bottom: 1px solid #1a1a1a; align-items: center; }
    .ladder-row:last-child { border-bottom: none; }
    .ladder-header { background: #151515; color: #666; font-weight: bold; text-transform: uppercase; font-size: 0.7rem; letter-spacing: 1px; }
    .level-col { font-weight: bold; }
    .price-col { font-family: 'Roboto Mono', monospace; color: #FFF; text-align: right; font-weight: bold; }
    .delta-col { font-size: 0.75rem; text-align: right; }
    .ajuste-row { background: #1A1A1A !important; border: 1px solid #FF980088; color: #FFF; }
    .pos-row { background: #1F0A0A; color: #FF4B4B; }
    .neg-row { background: #0A1F13; color: #00FFA3; }
    .highlight-row { background: #FFC107 !important; color: #000 !important; font-weight: bold; }
    .highlight-row .price-col, .highlight-row .level-col, .highlight-row .delta-col { color: #000 !important; }
    
    /* IA Banner */
    .ia-banner { background: #111; border: 1px solid #333; border-left: 8px solid #444; padding: 20px; border-radius: 8px; margin: 20px 0; }
    </style>
""", unsafe_allow_html=True)

# ══════════════════════════════════════════════════════════════════════════════
# FRAGMENTS
# ══════════════════════════════════════════════════════════════════════════════

@st.fragment(run_every=5)
def painel_tickers_topo():
    """Mini cards de cotações globais no topo do terminal."""
    global_data = get_global_markets_data()
    if not global_data: return

    # Suporte para formato com ou sem chave 'categories'
    categories = global_data.get("categories", global_data)
    
    # Mapeamento dos ativos solicitados pelo usuário
    targets = {
        "EWZ": "EWZ (Brazil ETF)",
        "EEM": "EEM (Emerging Markets)",
        "6L": "6L (Real CME)",
        "US02Y": "US 02Y (Yield)",
        "DI1F27": "DI1F27 (DI Futuro)",
        "DI1F28": "DI1F28 (DI Futuro)",
        "DI1F29": "DI1F29 (DI Futuro)",
        "DI1F31": "DI1F31 (DI Futuro)",
        "DI1F32": "DI1F32 (DI Futuro)",
        "DI1F40": "DI1F40 (DI Futuro)",
        "PBR": "PETR4 (ADR)",
        "VALE": "VALE (ADR)",
        "BRENT": "BRENT OIL"
    }
    
    found_assets = {}
    if isinstance(categories, dict):
        for cat_assets in categories.values():
            if not isinstance(cat_assets, list): continue
            for asset in cat_assets:
                for key, target_name in targets.items():
                    if asset.get('name') == target_name or asset.get("symbol") == key or asset.get("fallback_for") == key:
                        found_assets[key] = asset

    # Renderização em colunas
    target_keys = list(targets.keys())
    rows = [target_keys[i:i + 7] for i in range(0, len(target_keys), 7)]
    for row_keys in rows:
        cols = st.columns(len(row_keys))
        for i, key in enumerate(row_keys):
            with cols[i]:
                asset = found_assets.get(key)
                if asset:
                    try:
                        change = float(asset.get('change', 0) or 0)
                    except (TypeError, ValueError):
                        change = 0.0
                    color = "#00FFA3" if change >= 0 else "#FF4B4B"
                    try:
                        price = float(asset.get('price', 0) or 0)
                    except (TypeError, ValueError):
                        price = 0.0
                    # Formatação compacta para o topo
                    price_fmt = f"{price:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                    if key == "US02Y" or key.startswith("DI1"):
                        price_fmt = f"{price:.2f}%".replace(".", ",")
                    change_fmt = f"{change:+.2f}%"
                    if asset.get("change_bps") is not None:
                        change_bps = float(asset.get("change_bps") or 0)
                        color = "#00FFA3" if change_bps >= 0 else "#FF4B4B"
                        change_fmt = f"{change_bps:+.2f} bps".replace(".", ",")
                    st.markdown(f"""
                        <div style="background: #111; border: 1px solid #222; border-top: 2px solid {color}; padding: 8px; border-radius: 4px; text-align: center; box-shadow: 0 2px 5px rgba(0,0,0,0.3);">
                            <div style="font-size: 0.6rem; color: #888; font-weight: bold; text-transform: uppercase; letter-spacing: 1px;">{key}</div>
                            <div style="font-size: 1.1rem; font-weight: bold; color: #FFF; margin: 2px 0;">{price_fmt}</div>
                            <div style="font-size: 0.75rem; color: {color}; font-weight: bold;">{change_fmt}</div>
                        </div>
                    """, unsafe_allow_html=True)
                else:
                    st.markdown(f"""
                        <div style="background: #0A0A0A; border: 1px solid #222; padding: 8px; border-radius: 4px; text-align: center; color: #444;">
                            <div style="font-size: 0.6rem;">{key}</div>
                            <div style="font-size: 1.1rem;">---</div>
                        </div>
                    """, unsafe_allow_html=True)

    with st.expander("Fontes, horários e base das cotações", expanded=False):
        provenance_rows = []
        for key in target_keys:
            asset = found_assets.get(key)
            if not asset:
                provenance_rows.append({"Ativo": key, "Fonte": "indisponível", "Observação": "sem cotação", "Variação baseada em": "---", "Estado": "sem dado"})
                continue
            freshness, state = quote_freshness_label(asset)
            basis = asset.get("change_basis") or "base não informada pela fonte"
            observed = asset.get("source_timestamp") or asset.get("updated_at") or "horário não informado"
            provenance_rows.append({
                "Ativo": key,
                "Fonte": asset.get("source") or "fonte não identificada",
                "Observação": observed,
                "Variação baseada em": basis,
                "Estado": freshness,
            })
        st.dataframe(pd.DataFrame(provenance_rows), use_container_width=True, hide_index=True)


def render_terminal_market_brief(global_data=None, rtd_payload=None):
    """Show a sourced, deterministic reading without making a trade recommendation."""
    global_data = global_data or get_global_markets_data()
    di_regime = build_di_brasil_regime(global_data)
    rtd_payload = rtd_payload if rtd_payload is not None else fetch_app_state_fast("dados_mercado")
    rtd_audit = audit_rtd_payload(rtd_payload)
    flow_data = fetch_app_state_cached("fluxo_estrangeiro_b3")
    oil_data = _cached_oil_fundamentals()
    brief = build_terminal_market_brief(global_data, di_regime, rtd_audit, flow_data, oil_fundamentals=oil_data)

    st.markdown("#### LEITURA INTEGRADA DO PREGÃO")
    st.markdown(f"**{html.escape(brief['headline'])}**")
    if brief.get("evidence"):
        st.markdown("**O que está acontecendo**")
        for item in brief["evidence"]:
            st.markdown(f"- {html.escape(item)}")
    if brief.get("confirms"):
        st.markdown("**O que confirma**")
        for item in brief["confirms"]:
            st.markdown(f"- {html.escape(item)}")
    if brief.get("divergences"):
        st.markdown("**O que diverge**")
        for item in brief["divergences"]:
            st.markdown(f"- {html.escape(item)}")
    for note in brief.get("quality_notes", []):
        st.caption(f"Qualidade/alinhamento: {html.escape(note)}")
    global_timestamp = ((global_data or {}).get("metadata") or {}).get("generated_at_utc") or ((global_data or {}).get("metadata") or {}).get("full_timestamp")
    global_age = format_age(_global_market_payload_age_seconds(global_data)) if global_data else "sem snapshot"
    st.caption(f"Snapshot global: {global_age} · observação do snapshot: {global_timestamp or 'não informada'} · {brief.get('caveat', 'Sem dados suficientes; não é gerado sinal.')}")
    if rtd_audit.get("warnings"):
        st.caption("Qualidade RTD: " + " ".join(rtd_audit["warnings"]))


BR_TOP_MOVERS_TICKERS = {
    "PETR4": "PETR4.SA",
    "PETR3": "PETR3.SA",
    "VALE3": "VALE3.SA",
    "ITUB4": "ITUB4.SA",
    "BBDC4": "BBDC4.SA",
    "BBAS3": "BBAS3.SA",
    "B3SA3": "B3SA3.SA",
    "WEGE3": "WEGE3.SA",
    "ABEV3": "ABEV3.SA",
    "RENT3": "RENT3.SA",
    "LREN3": "LREN3.SA",
    "MGLU3": "MGLU3.SA",
    "PRIO3": "PRIO3.SA",
    "SUZB3": "SUZB3.SA",
    "JBSS3": "JBSS3.SA",
    "RAIL3": "RAIL3.SA",
    "ELET3": "ELET3.SA",
    "HAPV3": "HAPV3.SA",
    "CSNA3": "CSNA3.SA",
    "GGBR4": "GGBR4.SA",
    "CMIG4": "CMIG4.SA",
    "VIVT3": "VIVT3.SA",
    "RADL3": "RADL3.SA",
    "EQTL3": "EQTL3.SA",
    "EMBR3": "EMBR3.SA",
    "BRFS3": "BRFS3.SA",
    "BPAC11": "BPAC11.SA",
    "SANB11": "SANB11.SA",
}


def _get_secret_value(*names: str) -> str:
    for name in names:
        try:
            value = st.secrets.get(name, "")
            if value:
                return str(value)
        except Exception:
            pass
        value = os.environ.get(name, "")
        if value:
            return str(value)
    return ""


@st.cache_data(ttl=3600, show_spinner=False)
def _cached_oil_fundamentals(refresh_nonce: int = 0) -> dict:
    try:
        from execution.oil_intelligence import fetch_oil_fundamentals
    except Exception as exc:
        return {
            "status": "error",
            "source": "EIA WPSR",
            "series": {},
            "pressure": {"available": False},
            "failures": [f"Oil module import: {type(exc).__name__}"],
        }
    try:
        import inspect

        parameters = inspect.signature(fetch_oil_fundamentals).parameters
        if "api_key" in parameters:
            return fetch_oil_fundamentals(api_key=_get_secret_value("EIA_API_KEY"))
        return fetch_oil_fundamentals()
    except Exception as exc:
        return {
            "status": "error",
            "source": "EIA WPSR",
            "series": {},
            "pressure": {"available": False},
            "failures": [f"Oil fundamentals: {type(exc).__name__}"],
        }


def _oil_asset_quotes(global_data: dict | None) -> dict[str, dict]:
    try:
        from execution.oil_intelligence import extract_oil_asset_quotes
        return extract_oil_asset_quotes(global_data)
    except Exception:
        return {}


def _oil_series_field(definition, field: str, legacy_index: int, default: str = "") -> str:
    if hasattr(definition, field):
        return str(getattr(definition, field))
    if isinstance(definition, (tuple, list)) and len(definition) > legacy_index:
        return str(definition[legacy_index])
    return default


def _render_oil_ais_routes(go):
    import hashlib

    from execution.oil_ais import load_noaa_accessais_file, tanker_track_segments

    st.markdown("### Rotas AIS ao vivo")
    st.caption("Coleta automática enquanto esta página estiver aberta: Ormuz, Suez, Malaca e Golfo do México. O recorte cobre 84 graus² e não representa rastreamento global.")
    _render_open_waters_live_routes()

    st.markdown("### Rotas históricas de petroleiros")
    st.caption("Mapa interativo com posições AIS observadas. O arquivo NOAA é histórico e não representa rastreamento ao vivo.")
    st.markdown(
        "[Abrir NOAA AccessAIS](https://coast.noaa.gov/accessais/) · "
        "Selecione uma área costeira e período, escolha a classe Tanker e exporte CSV ou ZIP."
    )
    uploaded = st.file_uploader(
        "Importar exportação filtrada do NOAA AccessAIS",
        type=["csv", "zip"],
        key="oil_ais_upload",
        help="O arquivo é processado em memória; limite de 80 MB e 500 mil linhas.",
    )
    if uploaded is None:
        st.info("Envie um CSV/ZIP do NOAA AccessAIS para visualizar as trilhas. Nenhum navio ou posição será inventado.")
        st.caption("AIS identifica posições e características declaradas da embarcação; não confirma carga, volume transportado nem destino comercial.")
        return

    raw_bytes = uploaded.getvalue()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if st.session_state.get("oil_ais_upload_digest") != digest:
        st.session_state.pop("oil_ais_vessels", None)
        try:
            points = load_noaa_accessais_file(raw_bytes, uploaded.name)
        except (ValueError, OSError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
            st.session_state.pop("oil_ais_upload_digest", None)
            st.session_state.pop("oil_ais_points", None)
            st.warning(str(exc))
            return
        st.session_state["oil_ais_upload_digest"] = digest
        st.session_state["oil_ais_points"] = points

    points = st.session_state.get("oil_ais_points")
    if not isinstance(points, pd.DataFrame) or points.empty:
        st.warning("O arquivo não contém posições válidas identificadas como petroleiro (AIS 80–89). Confira a exportação e o filtro Tanker.")
        return

    vessel_summary = (
        points.groupby("mmsi", sort=False)
        .agg(vessel_name=("vessel_name", "first"), point_count=("timestamp", "size"))
        .sort_values("point_count", ascending=False)
    )
    vessels = [str(value) for value in vessel_summary.index]
    labels = {
        mmsi: f"{str(row.vessel_name).strip() or 'Petroleiro'} · {mmsi} ({int(row.point_count):,} pontos)"
        for mmsi, row in vessel_summary.iterrows()
    }
    default_vessels = vessels[:min(6, len(vessels))]
    selected = st.multiselect(
        "Embarcações",
        options=vessels,
        default=default_vessels,
        format_func=lambda value: labels.get(str(value), str(value)),
        key="oil_ais_vessels",
    )
    if len(selected) > 12:
        st.warning("Para manter o mapa responsivo, selecione até 12 embarcações.")
        selected = selected[:12]
    st.caption(
        f"{len(points):,} posições · {len(vessels)} embarcação(ões) · "
        f"{points['timestamp'].min():%Y-%m-%d %H:%M} a {points['timestamp'].max():%Y-%m-%d %H:%M} UTC · "
        "horários e trilhas do arquivo histórico"
    )
    if not selected:
        st.info("Selecione ao menos uma embarcação para desenhar as rotas.")
        return

    tracks = tanker_track_segments(points, selected)
    palette = ["#27d7c4", "#ff9f43", "#7dd3fc", "#c084fc", "#a3e635", "#fb7185", "#facc15", "#60a5fa", "#2dd4bf", "#e879f9", "#bef264", "#f97316"]
    fig = go.Figure()
    latest_lat, latest_lon, latest_text, latest_custom = [], [], [], []
    for vessel_index, track in enumerate(tracks):
        color = palette[vessel_index % len(palette)]
        for segment_index, segment in enumerate(track["segments"]):
            if len(segment) > 1200:
                indices = [round(i * (len(segment) - 1) / 1199) for i in range(1200)]
                segment = [segment[index] for index in indices]
            custom = [
                [point["timestamp"].strftime("%Y-%m-%d %H:%M:%S UTC"), point["sog"], point["cog"]]
                for point in segment
            ]
            fig.add_trace(go.Scattergeo(
                lat=[point["latitude"] for point in segment],
                lon=[point["longitude"] for point in segment],
                customdata=custom,
                mode="lines",
                name=track["name"],
                legendgroup=track["mmsi"],
                showlegend=segment_index == 0,
                line={"color": color, "width": 2.2},
                hovertemplate=(
                    f"{track['name']} · MMSI {track['mmsi']}<br>"
                    "%{customdata[0]}<br>Lat %{lat:.4f} · Lon %{lon:.4f}<br>"
                    "Velocidade %{customdata[1]} kn · Rumo %{customdata[2]}°<extra></extra>"
                ),
            ))
        vessel_points = points[points["mmsi"] == track["mmsi"]]
        if vessel_points.empty:
            continue
        last = vessel_points.sort_values("timestamp").iloc[-1]
        latest_lat.append(float(last["latitude"]))
        latest_lon.append(float(last["longitude"]))
        latest_text.append(track["name"])
        latest_custom.append([
            track["mmsi"], last["timestamp"].strftime("%Y-%m-%d %H:%M:%S UTC"),
            "—" if pd.isna(last["sog"]) else f"{float(last['sog']):.1f} kn",
            "—" if pd.isna(last["cog"]) else f"{float(last['cog']):.0f}°",
        ])

    if latest_lat:
        fig.add_trace(go.Scattergeo(
            lat=latest_lat, lon=latest_lon, text=latest_text, customdata=latest_custom,
            mode="markers+text", textposition="top right", name="Último ponto no arquivo",
            marker={"size": 8, "symbol": "diamond", "color": "#f8fafc", "line": {"color": "#111827", "width": 1}},
            hovertemplate=(
                "%{text} · MMSI %{customdata[0]}<br>Último ponto do arquivo: %{customdata[1]}<br>"
                "Velocidade %{customdata[2]} · Rumo %{customdata[3]}<br>"
                "Lat %{lat:.4f} · Lon %{lon:.4f}<extra></extra>"
            ),
        ))
    fig.update_layout(
        template="plotly_dark", height=570, margin={"l": 0, "r": 0, "t": 20, "b": 0},
        legend={"orientation": "h", "y": 1.02, "x": 0},
        geo={
            "projection": {"type": "natural earth"}, "fitbounds": "locations",
            "showland": True, "landcolor": "#18212b", "showocean": True,
            "oceancolor": "#091725", "showcoastlines": True,
            "coastlinecolor": "#7b8794", "showcountries": True,
            "countrycolor": "#334155", "bgcolor": "#0b1118",
        },
    )
    st.plotly_chart(fig, use_container_width=True, config={"displaylogo": False, "responsive": True}, key="oil_ais_route_map")
    st.caption("O losango marca apenas o último registro disponível no arquivo, não a posição atual. Lacunas superiores a 30 minutos ou 1 milha náutica são separadas para não sugerir continuidade sem observação.")


@st.fragment(run_every=5)
def _render_open_waters_live_routes():
    import plotly.graph_objects as go

    try:
        import pydeck as pdk
    except ImportError:
        pdk = None

    from execution.open_waters_ais import (
        OPEN_WATERS_REGIONS,
        OPEN_WATERS_SOURCE_CREDITS,
        build_open_waters_3d_payload,
        build_open_waters_odbl_export,
        get_open_waters_collector,
        open_waters_source_policy,
        tanker_tracks_from_points,
    )

    collector = get_open_waters_collector()
    collector.activate()
    points, status = collector.snapshot()
    region_col, view_col, center_col = st.columns([2.1, 1.2, 0.8])
    with region_col:
        region_name = st.selectbox("Corredor marítimo", list(OPEN_WATERS_REGIONS), key="oil_open_waters_region")
    with view_col:
        view_options = ["3D", "2D"] if pdk is not None else ["2D"]
        if pdk is None:
            st.caption("PyDeck indisponível; usando mapa 2D.")
        view_mode = st.radio("Visualização", view_options, horizontal=True, key="oil_open_waters_view")
    with center_col:
        st.write("")
        if st.button("Recentrar", key="oil_open_waters_recenter"):
            st.session_state["oil_open_waters_recenter_nonce"] = int(
                st.session_state.get("oil_open_waters_recenter_nonce", 0)
            ) + 1

    status_label = {
        "connecting": "conectando", "connected": "recebendo", "reconnecting": "reconectando", "idle": "aguardando",
    }.get(status.get("state"), "indisponível")
    if status.get("state") == "reconnecting":
        st.warning(f"Stream AIS {status_label}. A conexão tentará se recuperar automaticamente ({status.get('last_error') or 'sem detalhe'}).")
    if not points.empty:
        south, west, north, east = OPEN_WATERS_REGIONS[region_name]
        points = points[
            points["latitude"].between(south, north)
            & points["longitude"].between(west, east)
        ].copy()
    if points.empty:
        st.info(f"Stream Open Waters {status_label}. Aguardando posições verificadas de petroleiros em {region_name}.")
        return

    if view_mode == "3D":
        map_data = build_open_waters_3d_payload(points, limit=12)
        layers = []
        if map_data["routes"]:
            layers.append(pdk.Layer(
                "PathLayer", map_data["routes"], id="oil-ais-routes-3d",
                get_path="path", get_color="color", get_width=5,
                width_units="pixels", width_min_pixels=2, width_max_pixels=5,
                pickable=True, auto_highlight=True,
            ))
        hulls = [vessel for vessel in map_data["vessels"] if "polygon" in vessel]
        if hulls:
            layers.append(pdk.Layer(
                "PolygonLayer", hulls, id="oil-ais-vessels-3d",
                get_polygon="polygon", get_fill_color="color", get_line_color=[235, 247, 255, 235],
                get_line_width=1, line_width_min_pixels=1, extruded=True,
                get_elevation=850, elevation_scale=1, wireframe=False,
                pickable=True, auto_highlight=True,
            ))
            layers.append(pdk.Layer(
                "TextLayer", hulls, id="oil-ais-heading-3d",
                get_position="position", get_text="heading_marker",
                get_angle="heading_angle", get_size=22, size_units="pixels",
                get_color=[245, 250, 255, 255],
                get_text_anchor="middle", get_alignment_baseline="center",
                pickable=True,
            ))
        unoriented_vessels = [vessel for vessel in map_data["vessels"] if "polygon" not in vessel]
        if unoriented_vessels:
            layers.append(pdk.Layer(
                "ScatterplotLayer", unoriented_vessels, id="oil-ais-position-points",
                get_position="position", get_radius=220, radius_units="meters",
                radius_min_pixels=3, radius_max_pixels=7,
                get_fill_color=[245, 250, 255, 230], get_line_color=[9, 20, 32, 255],
                stroked=True, line_width_min_pixels=1, pickable=True,
            ))

        south, west, north, east = OPEN_WATERS_REGIONS[region_name]
        view = pdk.ViewState(
            latitude=(south + north) / 2,
            longitude=(west + east) / 2,
            zoom=8.2 if region_name == "Canal de Suez" else 7.9,
            pitch=56,
            bearing=-24,
        )
        deck = pdk.Deck(
            layers=layers,
            initial_view_state=view,
            map_provider="maplibre",
            map_style="https://tiles.openfreemap.org/styles/dark",
            tooltip={
                "html": (
                    "<b>{name}</b><br/>MMSI {mmsi}<br/>Último sinal: {timestamp}<br/>"
                    "Velocidade: {sog} kn<br/>Rumo: {cog}°<br/>Fonte AIS: {source}"
                ),
                "style": {"backgroundColor": "#101923", "color": "#f3f7fb", "fontSize": "12px"},
            },
        )
        recenter_nonce = int(st.session_state.get("oil_open_waters_recenter_nonce", 0))
        st.pydeck_chart(
            deck, use_container_width=True, height=650,
            key=f"oil_open_waters_live_map_3d_{recenter_nonce}",
        )
        if not map_data["routes"]:
            st.caption("As trilhas aparecem depois de receber mais de uma posição para a mesma embarcação. Os cascos indicam apenas posições observadas.")
        st.caption("Cascos ampliados e setas orientadas pelo rumo AIS, sem escala náutica. Arraste para navegar; use o botão direito/gesto de rotação para mudar a câmera.")
        st.caption("Mapa-base: OpenFreeMap · OpenMapTiles · OpenStreetMap")
    else:
        tracks = tanker_tracks_from_points(points, limit=12)
        colors = ["#27d7c4", "#ff9f43", "#7dd3fc", "#c084fc", "#a3e635", "#fb7185", "#facc15", "#60a5fa", "#2dd4bf", "#e879f9", "#bef264", "#f97316"]
        fig = go.Figure()
        latest_lat, latest_lon, latest_text, latest_custom = [], [], [], []
        for index, track in enumerate(tracks):
            color = colors[index % len(colors)]
            for segment_index, segment in enumerate(track["segments"]):
                if len(segment) > 900:
                    indices = [round(i * (len(segment) - 1) / 899) for i in range(900)]
                    segment = [segment[item] for item in indices]
                fig.add_trace(go.Scattergeo(
                    lat=[point["latitude"] for point in segment],
                    lon=[point["longitude"] for point in segment],
                    mode="lines", name=track["name"], legendgroup=track["mmsi"],
                    showlegend=segment_index == 0, line={"color": color, "width": 2.2},
                    customdata=[[point["timestamp"].strftime("%H:%M:%S UTC"), point["sog"], point["cog"]] for point in segment],
                    hovertemplate=(f"{track['name']} · MMSI {track['mmsi']}<br>%{{customdata[0]}}<br>"
                                   "Lat %{lat:.4f} · Lon %{lon:.4f}<br>Velocidade %{customdata[1]} kn · Rumo %{customdata[2]}°<extra></extra>"),
                ))
            latest = points[points["mmsi"] == track["mmsi"]].sort_values("timestamp").iloc[-1]
            latest_lat.append(float(latest["latitude"]))
            latest_lon.append(float(latest["longitude"]))
            latest_text.append(track["name"])
            age_seconds = max(0, int((pd.Timestamp.now(tz="UTC") - latest["timestamp"]).total_seconds()))
            latest_custom.append([track["mmsi"], latest["timestamp"].strftime("%Y-%m-%d %H:%M:%S UTC"), age_seconds, latest.get("source", "Open Waters AIS")])
        fig.add_trace(go.Scattergeo(
            lat=latest_lat, lon=latest_lon, text=latest_text, customdata=latest_custom,
            mode="markers+text", textposition="top right", name="Última posição recebida",
            marker={"size": 8, "symbol": "diamond", "color": "#f8fafc", "line": {"color": "#111827", "width": 1}},
            hovertemplate=("%{text} · MMSI %{customdata[0]}<br>Último sinal: %{customdata[1]}<br>"
                           "Idade do sinal: %{customdata[2]} s<br>Fonte: %{customdata[3]}<br>Lat %{lat:.4f} · Lon %{lon:.4f}<extra></extra>"),
        ))
        fig.update_layout(
            template="plotly_dark", height=570, margin={"l": 0, "r": 0, "t": 20, "b": 0},
            legend={"orientation": "h", "y": 1.02, "x": 0},
            geo={"projection": {"type": "natural earth"}, "fitbounds": "locations",
                 "showland": True, "landcolor": "#18212b", "showocean": True,
                 "oceancolor": "#091725", "showcoastlines": True,
                 "coastlinecolor": "#7b8794", "showcountries": True,
                 "countrycolor": "#334155", "bgcolor": "#0b1118"},
        )
        st.plotly_chart(fig, use_container_width=True, config={"displaylogo": False, "responsive": True}, key="oil_open_waters_live_map_2d")
    st.caption(
        f"{region_name} · Open Waters AIS · status {status_label} · {len(points):,} posições · "
        f"último sinal {points['timestamp'].max():%Y-%m-%d %H:%M:%S UTC} · "
        "trilhas mantidas em memória por até 6 horas enquanto há visualização ativa."
    )
    source_policies = sorted({open_waters_source_policy(value) for value in points["source"] if open_waters_source_policy(value)})
    credits = " · ".join(OPEN_WATERS_SOURCE_CREDITS[value] for value in source_policies)
    st.caption("Créditos da visualização: " + credits + " · source original aparece no hover.")
    volunteer_count = int(points["source"].map(open_waters_source_policy).eq("volunteer_odbl").sum())
    if volunteer_count:
        export_bytes = build_open_waters_odbl_export(points)
        st.download_button(
            "Baixar amostra voluntária (ODbL)",
            data=export_bytes,
            file_name="open-waters-volunteer-ais.zip",
            mime="application/zip",
            key="oil_open_waters_odbl_export",
        )
    st.markdown("[Fontes e licenças AIS](https://openwaters.io/ais/faq/license/) · [Termos Open Waters](https://openwaters.io/terms/)")
    st.caption("Uso anônimo gratuito somente não comercial. Dados podem atrasar ou faltar; AIS não confirma carga/volume nem serve para navegação.")


def pagina_petroleo():
    import plotly.graph_objects as go

    try:
        from execution.oil_intelligence import EIA_SERIES
    except Exception as exc:
        EIA_SERIES = {}
        st.warning(f"Módulo de fundamentos EIA indisponível nesta sessão ({type(exc).__name__}). As cotações de mercado continuam independentes.")

    st.markdown("## 🛢️ Petróleo")
    st.caption("Preço de mercado do dashboard + balanço semanal oficial dos EUA. Fundamentos são contexto, não previsão nem sinal de compra/venda.")

    market_data = get_global_markets_data()
    quotes = _oil_asset_quotes(market_data)
    quote_cols = st.columns(2)
    for col, label in zip(quote_cols, ("Brent", "WTI")):
        quote = quotes.get(label)
        if not quote:
            col.metric(f"Petróleo {label}", "Sem cotação")
            continue
        price = quote.get("price", quote.get("last"))
        change = quote.get("change")
        price_text = _fmt_br_money(price) if price is not None else "---"
        change_text = f"{float(change):+.2f}%" if isinstance(change, (int, float)) else None
        col.metric(f"Petróleo {label}", price_text, change_text)
        source = quote.get("source") or "fonte do snapshot global"
        quote_kind = "WebSocket" if quote.get("is_realtime") else "snapshot/fallback"
        col.caption(f"{quote_kind} · {source} · {quote.get('source_timestamp') or 'horário não informado'}")

    if "oil_refresh_nonce" not in st.session_state:
        st.session_state["oil_refresh_nonce"] = 0
    refresh_col, source_col = st.columns([1, 3])
    with refresh_col:
        if st.button("↻ Atualizar fundamentos", key="oil_refresh"):
            st.session_state["oil_refresh_nonce"] += 1
    with source_col:
        st.caption("EIA WPSR oficial · arquivo histórico sem chave · atualização semanal · cache de até 1 hora")
    st.markdown("[Relatório semanal WPSR da EIA](https://www.eia.gov/petroleum/supply/weekly/) · [Arquivo histórico XLSX](https://ir.eia.gov/wpsr/psw02.2.xlsx)")

    with st.spinner("Lendo fundamentos semanais oficiais da EIA…"):
        fundamentals = _cached_oil_fundamentals(int(st.session_state["oil_refresh_nonce"]))

    pressure = fundamentals.get("pressure") or {}
    if pressure.get("available"):
        score = pressure.get("score")
        st.markdown(f"### {html.escape(str(pressure.get('regime') or 'Fundamentos mistos'))}")
        if score is not None:
            st.progress(min(1.0, max(0.0, (float(score) + 100.0) / 200.0)), text=f"Pressão fundamental: {float(score):+.0f} / 100 · positivo = balanço relativamente mais apertado")
        st.caption("Índice heurístico transparente, não é probabilidade nem recomendação. Não substitui confirmação de preço.")
        if pressure.get("components"):
            st.dataframe(pd.DataFrame(pressure["components"]), use_container_width=True, hide_index=True)
    elif fundamentals.get("status") == "partial":
        st.warning("A EIA não entregou cobertura suficiente nesta consulta. Nenhum valor foi estimado ou preenchido.")
    elif fundamentals.get("status") == "missing_key":
        st.info("Esta instância ainda está com o coletor antigo da EIA. A coleta sem chave está disponível na versão atual; o app precisa concluir a atualização para habilitá-la.")

    series_rows = fundamentals.get("series") or {}
    main_metrics = ["crude_stocks", "gasoline_stocks", "distillate_stocks", "spr_stocks"]
    metric_cols = st.columns(4)
    for col, key in zip(metric_cols, main_metrics):
        definition = EIA_SERIES.get(key)
        if definition is None:
            col.metric(key.replace("_", " ").title(), "Sem dado")
            continue
        metric = (pressure.get("metrics") or {}).get(key) or {}
        label = _oil_series_field(definition, "label", 2, key.replace("_", " ").title())
        series_id = _oil_series_field(definition, "series_id", 1, "EIA")
        if metric.get("available"):
            latest = float(metric["latest"])
            weekly_change = metric.get("weekly_change")
            col.metric(label, f"{latest:,.0f} mil bbl", f"{weekly_change:+,.0f} mil bbl vs semana anterior" if weekly_change is not None else None)
            col.caption(f"Semana de {metric.get('latest_period')} · EIA {series_id}")
        else:
            col.metric(label, "Sem dado")

    if series_rows:
        stock_fig = go.Figure()
        for key in ("crude_stocks", "gasoline_stocks", "distillate_stocks"):
            rows = series_rows.get(key) or []
            if rows:
                stock_fig.add_trace(go.Scatter(
                    x=[row["period"] for row in reversed(rows)],
                    y=[row["value"] for row in reversed(rows)],
                    name=_oil_series_field(EIA_SERIES[key], "label", 2, key),
                    mode="lines",
                ))
        stock_fig.update_layout(
            title="Estoques semanais · mil barris", template="plotly_dark", height=360,
            margin=dict(l=20, r=20, t=45, b=20), legend=dict(orientation="h", y=1.08),
            xaxis_title=None, yaxis_title="Mil barris",
        )
        st.plotly_chart(stock_fig, use_container_width=True, config={"displaylogo": False, "responsive": True})

        flow_keys = ("crude_production", "crude_imports", "crude_exports", "product_supplied")
        flow_fig = go.Figure()
        for key in flow_keys:
            rows = series_rows.get(key) or []
            if rows:
                flow_fig.add_trace(go.Scatter(
                    x=[row["period"] for row in reversed(rows)],
                    y=[row["value"] for row in reversed(rows)],
                    name=_oil_series_field(EIA_SERIES[key], "label", 2, key),
                    mode="lines",
                ))
        if flow_fig.data:
            flow_fig.update_layout(
                title="Oferta, comércio e proxy de demanda · mil barris/dia", template="plotly_dark", height=360,
                margin=dict(l=20, r=20, t=45, b=20), legend=dict(orientation="h", y=1.08),
                xaxis_title=None, yaxis_title="Mil barris/dia",
            )
            st.plotly_chart(flow_fig, use_container_width=True, config={"displaylogo": False, "responsive": True})

        table_rows = []
        metrics = pressure.get("metrics") or {}
        for key, definition in EIA_SERIES.items():
            metric = metrics.get(key) or {}
            if not metric.get("available"):
                continue
            table_rows.append({
                "Indicador": _oil_series_field(definition, "label", 2, key), "Último": metric.get("latest"),
                "Unidade": _oil_series_field(definition, "unit", 3),
                "Semana": metric.get("latest_period"), "Variação semanal": metric.get("weekly_change"),
                "Desvio sazonal (%)": metric.get("seasonal_deviation_pct"),
                "Série EIA": _oil_series_field(definition, "series_id", 1),
            })
        if table_rows:
            with st.expander("Séries, período e detalhes de cálculo", expanded=False):
                st.dataframe(pd.DataFrame(table_rows), use_container_width=True, hide_index=True)
                st.caption(f"Fonte: {fundamentals.get('source')} · coleta {fundamentals.get('fetched_at') or 'não informada'} · {fundamentals.get('quality_note', '')}")
    elif fundamentals.get("status") == "error":
        st.error("Não foi possível ler o arquivo público da EIA agora. Os preços Brent/WTI continuam disponíveis.")
        with st.expander("Diagnóstico da fonte"):
            st.write(fundamentals.get("failures", []))

    _render_oil_ais_routes(go)
    st.caption("O WPSR é semanal, normalmente publicado às quartas-feiras, com ajustes em feriados. Fundamentos não são cotações em tempo real.")


def _fmt_br_money(value) -> str:
    try:
        num = float(value)
        return f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "---"


def _build_top_movers_payload(rows: list[dict], limit: int, source: str) -> dict:
    rows = [row for row in rows if isinstance(row.get("change"), (int, float))]
    rows.sort(key=lambda item: item.get("change", 0), reverse=True)
    gainers = [row for row in rows if row.get("change", 0) >= 0][:limit]
    losers = sorted([row for row in rows if row.get("change", 0) < 0], key=lambda item: item.get("change", 0))[:limit]
    updated_at = ""
    for row in rows:
        if row.get("updated_at"):
            updated_at = str(row.get("updated_at"))
            break
    if not updated_at:
        updated_at = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M:%S")
    return {
        "gainers": gainers,
        "losers": losers,
        "updated_at": updated_at,
        "source": source,
        "rows_count": len(rows),
    }


def _chunked(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _first_present(*values):
    for value in values:
        if value is not None:
            return value
    return None


def _parse_brapi_quote_item(item: dict) -> dict | None:
    quote = item.get("data") if isinstance(item.get("data"), dict) else item
    ticker = str(item.get("requestedSymbol") or item.get("symbol") or quote.get("symbol") or quote.get("stock") or "").replace(".SA", "").upper()
    if not ticker:
        return None
    price = _first_present(quote.get("regularMarketPrice"), quote.get("price"), quote.get("close"))
    change = _first_present(quote.get("regularMarketChangePercent"), quote.get("change"), quote.get("changePercent"))
    change_abs = quote.get("regularMarketChange")
    prev_close = _first_present(quote.get("regularMarketPreviousClose"), quote.get("previousClose"))
    if change_abs is None and price is not None and prev_close:
        try:
            change_abs = float(price) - float(prev_close)
        except Exception:
            change_abs = None
    market_time = quote.get("regularMarketTime") or quote.get("updatedAt")
    updated_at = ""
    if market_time:
        try:
            updated_at = pd.to_datetime(market_time, utc=True).tz_convert("America/Sao_Paulo").strftime("%H:%M:%S")
        except Exception:
            updated_at = str(market_time)[11:19] if len(str(market_time)) >= 19 else str(market_time)

    return {
        "ticker": ticker,
        "symbol": ticker,
        "price": float(price) if price is not None else None,
        "change": float(change) if change is not None else None,
        "change_abs": float(change_abs) if change_abs is not None else 0.0,
        "change_5m": None,
        "volume": quote.get("regularMarketVolume") or quote.get("volume"),
        "updated_at": updated_at,
    }


def _fetch_top_movers_brapi(limit: int = 6) -> dict:
    token = _get_secret_value("BRAPI_TOKEN", "BRAPI_API_KEY")
    try:
        rows = []
        for batch in _chunked(list(BR_TOP_MOVERS_TICKERS.keys()), 20):
            params = {
                "symbols": ",".join(batch),
                "range": "5d",
                "interval": "5m",
                "fundamental": "false",
            }
            if token:
                params["token"] = token

            try:
                response = requests.get("https://brapi.dev/api/v2/stocks/quote", params=params, timeout=4)
                response.raise_for_status()
                payload = response.json()
                results = payload.get("results") or []
            except Exception:
                results = []
                for single_symbol in batch:
                    single_params = {
                        "symbols": single_symbol,
                        "fundamental": "false",
                    }
                    if token:
                        single_params["token"] = token
                    try:
                        single_response = requests.get("https://brapi.dev/api/v2/stocks/quote", params=single_params, timeout=3)
                        single_response.raise_for_status()
                        results.extend(single_response.json().get("results") or [])
                    except Exception:
                        continue
                    time.sleep(0.05)

            if not isinstance(results, list):
                continue

            for item in results:
                parsed = _parse_brapi_quote_item(item)
                if parsed:
                    rows.append(parsed)

            time.sleep(0.03)

        if rows:
            mark_source("Top Movers Brasil", "ok", rows=len(rows), message="Ranking B3 via Brapi.", source="Brapi")
            return _build_top_movers_payload(rows, limit, "Brapi")
        mark_source("Top Movers Brasil", "error", message="Brapi retornou vazio.", source="Brapi")
        return {}
    except Exception as e:
        mark_source("Top Movers Brasil", "error", message=str(e), source="Brapi")
        return {}


def _fetch_top_movers_yfinance(limit: int = 6) -> dict:
    try:
        import yfinance as yf

        symbols = list(BR_TOP_MOVERS_TICKERS.values())
        df = yf.download(
            symbols,
            period="5d",
            interval="5m",
            group_by="ticker",
            progress=False,
            auto_adjust=False,
            prepost=False,
            threads=False,
            timeout=6,
        )
        if df is None or df.empty:
            mark_source("Top Movers Brasil", "error", message="Yahoo Finance retornou vazio.", source="Yahoo Finance")
            return {}

        rows = []
        for ticker, yf_symbol in BR_TOP_MOVERS_TICKERS.items():
            try:
                ticker_df = df[yf_symbol] if isinstance(df.columns, pd.MultiIndex) else df
                ticker_df = ticker_df.dropna(subset=["Close"])
                if ticker_df.empty:
                    continue

                last_session_date = ticker_df.index[-1].date()
                intraday = ticker_df[ticker_df.index.date == last_session_date]
                if intraday.empty:
                    intraday = ticker_df.tail(1)

                last = float(intraday["Close"].iloc[-1])
                open_price = float(intraday["Open"].dropna().iloc[0]) if "Open" in intraday else last
                previous_sessions = ticker_df[ticker_df.index.date < last_session_date]
                prev_close = float(previous_sessions["Close"].dropna().iloc[-1]) if not previous_sessions.empty else open_price
                reference = prev_close if prev_close > 0 else open_price
                day_change = ((last - reference) / reference) * 100 if reference else 0.0
                day_change_abs = last - reference

                five_min_change = None
                if len(intraday) >= 2:
                    prev_5m = float(intraday["Close"].iloc[-2])
                    if prev_5m:
                        five_min_change = ((last - prev_5m) / prev_5m) * 100

                volume = None
                if "Volume" in intraday:
                    vol_series = intraday["Volume"].dropna()
                    if not vol_series.empty:
                        volume = float(vol_series.sum())

                rows.append({
                    "ticker": ticker,
                    "symbol": yf_symbol,
                    "price": last,
                    "change": day_change,
                    "change_abs": day_change_abs,
                    "change_5m": five_min_change,
                    "volume": volume,
                })
            except Exception:
                continue

        mark_source("Top Movers Brasil", "ok" if rows else "error", rows=len(rows), message="Ranking B3 via Yahoo Finance.", source="Yahoo Finance")
        return _build_top_movers_payload(rows, limit, "Yahoo Finance") if rows else {}
    except Exception as e:
        mark_source("Top Movers Brasil", "error", message=str(e), source="Yahoo Finance")
        return {}


@st.cache_data(ttl=600, show_spinner=False)
def get_top_movers_brasil(limit: int = 6) -> dict:
    """Ranking diário B3: Yahoo Finance prioritário, Brapi como fallback."""
    from execution.top_movers import choose_top_movers_payload

    yf_payload = _fetch_top_movers_yfinance(limit)
    minimum_rows = max(limit * 2, 10)
    if yf_payload and int(yf_payload.get("rows_count") or 0) >= minimum_rows:
        return yf_payload

    brapi_payload = _fetch_top_movers_brapi(limit)
    return choose_top_movers_payload(yf_payload, brapi_payload, minimum_rows)


def render_top_movers_brasil():
    movers = get_top_movers_brasil()
    gainers = movers.get("gainers") or []
    losers = movers.get("losers") or []
    if not gainers and not losers:
        st.info("Top Movers Brasil indisponivel agora. Tentando novamente no proximo ciclo de cache.")
        return

    def render_row(item, positive: bool) -> str:
        color = "#00FFA3" if positive else "#FF4B4B"
        bg = "rgba(0,255,163,.07)" if positive else "rgba(255,75,75,.08)"
        five = item.get("change_5m")
        accel = ""
        if isinstance(five, (int, float)):
            five_color = "#00FFA3" if five >= 0 else "#FF4B4B"
            arrow = "▲" if five >= 0 else "▼"
            accel = f"<span class='tm-five' style='color:{five_color};'>{arrow} 5m {five:+.2f}%</span>"
        return textwrap.dedent(f"""
            <div class="tm-row" style="background:{bg};">
              <div>
                <strong>{html.escape(str(item.get('ticker', '---')))}</strong>
                <span>{html.escape(str(item.get('symbol', '')))}</span>
              </div>
              <div class="tm-price">{_fmt_br_money(item.get('price'))}</div>
              <div class="tm-change" style="color:{color};">{float(item.get('change') or 0):+.2f}%</div>
              <div class="tm-abs" style="color:{color};">{float(item.get('change_abs') or 0):+.2f}</div>
              {accel}
            </div>
        """).strip()

    css = """
    <style>
    .tm-wrap{border:1px solid #1E293B;background:#07111F;border-radius:10px;padding:14px;margin:14px 0 18px 0;}
    .tm-head{display:flex;justify-content:space-between;gap:12px;align-items:end;margin-bottom:10px;}
    .tm-title{color:#F8FAFC;font-weight:950;font-size:1.05rem;}
    .tm-sub{color:#94A3B8;font-size:.72rem;font-weight:800;}
    .tm-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;}
    .tm-box{border:1px solid #172338;border-radius:8px;padding:10px;background:#0B1220;}
    .tm-box h4{margin:0 0 8px 0;font-size:.78rem;text-transform:uppercase;letter-spacing:.04em;color:#CBD5E1;}
    .tm-row{display:grid;grid-template-columns:1.15fr .8fr .62fr .6fr .75fr;gap:8px;align-items:center;border:1px solid #1F2A3D;border-radius:7px;padding:8px 9px;margin-bottom:7px;}
    .tm-row strong{display:block;color:#FFF;font-size:.88rem;line-height:1.05;}
    .tm-row span{display:block;color:#64748B;font-size:.62rem;font-weight:800;margin-top:2px;}
    .tm-price,.tm-change,.tm-abs{font-weight:950;color:#F8FAFC;text-align:right;}
    .tm-five{text-align:right;font-size:.65rem!important;font-weight:950!important;}
    @media(max-width:900px){.tm-grid{grid-template-columns:1fr}.tm-row{grid-template-columns:1fr .8fr .65fr}.tm-abs,.tm-five{display:none!important;}}
    </style>
    """
    html_block = textwrap.dedent(f"""
        {css}
        <section class="tm-wrap">
          <div class="tm-head">
            <div>
              <div class="tm-title">Top Movers Brasil</div>
              <div class="tm-sub">Altas e baixas do dia | Fonte: {html.escape(str(movers.get('source') or 'Yahoo Finance/Brapi'))} | Atualizado {html.escape(str(movers.get('updated_at') or '---'))}</div>
            </div>
          </div>
          <div class="tm-grid">
            <div class="tm-box">
              <h4>Maiores altas</h4>
              {''.join(render_row(item, True) for item in gainers)}
            </div>
            <div class="tm-box">
              <h4>Maiores baixas</h4>
              {''.join(render_row(item, False) for item in losers)}
            </div>
          </div>
        </section>
    """).strip()
    components.html(html_block, height=520, scrolling=False)


GLOBAL_LINE_CHART_GROUPS = {
    "S&P 500 x Brent": {
        "S&P 500": "^GSPC",
        "Brent": "BZ=F",
    },
    "EWZ x USDBRL": {
        "EWZ": "EWZ",
        "USDBRL": "BRL=X",
    },
    "6L1 x DXY": {
        "6L1": "6L=F",
        "DXY": "DX-Y.NYB",
    },
    "ADRs Brasil": {
        "PBR": "PBR",
        "VALE": "VALE",
        "ITUB": "ITUB",
        "BDORY": "BDORY",
        "EWS": "EWS",
        "BBD": "BBD",
    },
}


CURRENCY_PERFORMANCE_GROUP = {
    "DXY": "DX-Y.NYB",
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "USDJPY": "JPY=X",
    "USDCHF": "CHF=X",
    "AUDUSD": "AUDUSD=X",
    "NZDUSD": "NZDUSD=X",
    "USDCAD": "CAD=X",
}

CURRENCY_PERFORMANCE_COLORS = {
    "DXY": "#F8FAFC",
    "EURUSD": "#38BDF8",
    "GBPUSD": "#84CC16",
    "USDJPY": "#F43F5E",
    "USDCHF": "#A78BFA",
    "AUDUSD": "#22C55E",
    "NZDUSD": "#14B8A6",
    "USDCAD": "#FB923C",
}

FX_COMMAND_PAIRS = [
    ("EURUSD", "EURUSD=X", "EUR", "USD"),
    ("GBPUSD", "GBPUSD=X", "GBP", "USD"),
    ("USDJPY", "JPY=X", "USD", "JPY"),
    ("USDCHF", "CHF=X", "USD", "CHF"),
    ("USDCAD", "CAD=X", "USD", "CAD"),
    ("AUDUSD", "AUDUSD=X", "AUD", "USD"),
    ("NZDUSD", "NZDUSD=X", "NZD", "USD"),
    ("EURGBP", "EURGBP=X", "EUR", "GBP"),
    ("EURJPY", "EURJPY=X", "EUR", "JPY"),
    ("GBPJPY", "GBPJPY=X", "GBP", "JPY"),
    ("AUDJPY", "AUDJPY=X", "AUD", "JPY"),
    ("USDBRL", "BRL=X", "USD", "BRL"),
    ("USDMXN", "MXN=X", "USD", "MXN"),
    ("USDZAR", "ZAR=X", "USD", "ZAR"),
    ("USDTRY", "TRY=X", "USD", "TRY"),
]

FX_COMMAND_CORE_CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"]
FX_COMMAND_CURRENCIES = FX_COMMAND_CORE_CURRENCIES + ["BRL", "MXN", "ZAR", "TRY"]
FX_COMMAND_PAIR_MAP = {label: ticker for label, ticker, _base, _quote in FX_COMMAND_PAIRS}
FX_COMMAND_PAIR_META = {label: {"base": base, "quote": quote} for label, _ticker, base, quote in FX_COMMAND_PAIRS}
FX_COMMAND_PAIR_GROUPS = {
    **{pair: "Majors" for pair in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD")},
    **{pair: "Crosses" for pair in ("EURGBP", "EURJPY", "GBPJPY", "AUDJPY")},
    **{pair: "Emergentes" for pair in ("USDBRL", "USDMXN", "USDZAR", "USDTRY")},
}
FX_COMMAND_INTRADAY_EXPECTED = {
    "EURUSD": {"DXY": "inversa", "US02Y": "inversa", "US10Y": "inversa"},
    "GBPUSD": {"DXY": "inversa", "US02Y": "inversa", "US10Y": "inversa"},
    "USDJPY": {"DXY": "direta", "US02Y": "direta", "US10Y": "direta"},
    "USDCHF": {"DXY": "direta"},
    "USDCAD": {"DXY": "direta"},
    "AUDUSD": {"DXY": "inversa", "SPX": "direta", "VIX": "inversa"},
    "NZDUSD": {"DXY": "inversa", "SPX": "direta", "VIX": "inversa"},
    "EURJPY": {"SPX": "direta", "VIX": "inversa"},
    "GBPJPY": {"SPX": "direta", "VIX": "inversa"},
    "AUDJPY": {"SPX": "direta", "VIX": "inversa"},
    "USDBRL": {"VIX": "direta", "SPX": "inversa"},
    "USDMXN": {"VIX": "direta", "SPX": "inversa"},
    "USDZAR": {"VIX": "direta", "SPX": "inversa"},
    "USDTRY": {"VIX": "direta", "SPX": "inversa"},
}
FX_COMMAND_DIRECT_DRIVERS = {
    "EURUSD": "DXY inverso + Treasury 2Y como proxy EUA; Fed–BCE não calculado",
    "GBPUSD": "DXY inverso + Treasury 2Y como proxy EUA; Fed–BoE não calculado",
    "USDJPY": "DXY + Treasuries EUA; Fed–BoJ não calculado",
    "USDCHF": "DXY + VIX como proxy de risco; sem diferencial local",
    "USDCAD": "DXY + WTI; Fed–BoC não calculado",
    "AUDUSD": "DXY + S&P/cobre como proxies; Fed–RBA não calculado",
    "NZDUSD": "DXY + S&P como proxy de risco; Fed–RBNZ não calculado",
    "EURGBP": "Cross sem USD; diferencial BCE–BoE não disponível neste painel",
    "EURJPY": "Cross sem USD; sensível a juros relativos e risco, sem diferencial local",
    "GBPJPY": "Cross sem USD e de alta volatilidade; juros relativos não calculados",
    "AUDJPY": "Cross sem USD e proxy de apetite por risco via S&P/VIX",
    "USDBRL": "Emergente: risco global e fatores locais; política/notícias brasileiras não pontuadas aqui",
    "USDMXN": "Emergente: risco global e fatores locais; política/notícias mexicanas não pontuadas aqui",
    "USDZAR": "Emergente: risco global e fatores locais; política/notícias sul-africanas não pontuadas aqui",
    "USDTRY": "Emergente: risco global e fatores locais; política/notícias turcas não pontuadas aqui",
}


@st.cache_data(ttl=600, show_spinner=False)
def get_terminal_global_line_chart_data(tickers: tuple[tuple[str, str], ...], period: str = "1d", interval: str = "5m", forward_fill: bool = True) -> pd.DataFrame:
    try:
        import yfinance as yf

        tickers_map = dict(tickers)
        symbols = list(tickers_map.values())
        data = yf.download(
            symbols,
            period=period,
            interval=interval,
            group_by="ticker",
            progress=False,
            auto_adjust=False,
            prepost=True,
            threads=False,
            timeout=6,
        )
        if data is None or data.empty:
            mark_source("Grafico Linha Terminal", "error", message="Yahoo Finance retornou vazio.", source="yfinance")
            return pd.DataFrame()

        series = {}
        for label, symbol in tickers_map.items():
            try:
                if isinstance(data.columns, pd.MultiIndex):
                    if symbol in set(data.columns.get_level_values(0)):
                        close = data[symbol]["Close"].dropna()
                    elif "Close" in set(data.columns.get_level_values(0)) and symbol in data["Close"].columns:
                        close = data["Close"][symbol].dropna()
                    else:
                        continue
                else:
                    close = data["Close"].dropna() if "Close" in data.columns else pd.Series(dtype=float)
                if close.empty:
                    continue
                first = float(close.iloc[0])
                if first:
                    series[label] = ((close.astype(float) / first) - 1.0) * 100.0
            except Exception:
                continue

        if not series:
            mark_source("Grafico Linha Terminal", "error", message="Nenhuma serie valida.", source="yfinance")
            return pd.DataFrame()

        df = pd.DataFrame(series).sort_index()
        if forward_fill:
            df = df.ffill()
        df = df.dropna(how="all")
        try:
            br_tz = ZoneInfo("America/Sao_Paulo")
            if getattr(df.index, "tz", None) is None:
                br_index = pd.to_datetime(df.index).tz_localize("UTC").tz_convert(br_tz)
            else:
                br_index = pd.to_datetime(df.index).tz_convert(br_tz)
            today_br = datetime.now(br_tz).date()
            df = df[br_index.date == today_br]
            df.index = br_index[br_index.date == today_br]
        except Exception:
            pass
        df = df.tail(180)
        mark_source("Grafico Linha Terminal", "ok", rows=len(df), message=", ".join(tickers_map.keys()) + " carregados.", source="yfinance")
        return df
    except Exception as e:
        mark_source("Grafico Linha Terminal", "error", message=str(e), source="yfinance")
        return pd.DataFrame()


def render_terminal_line_chart_pair(title: str, tickers_map: dict, colors: dict):
    df = get_terminal_global_line_chart_data(tuple(tickers_map.items()))
    if df.empty:
        st.info(f"Grafico comparativo {title} indisponivel agora.")
        return

    import plotly.graph_objects as go

    plot_df = df.reset_index(drop=True).copy()
    hover_labels = [
        idx.strftime("%d/%m %H:%M") if hasattr(idx, "strftime") else str(idx)
        for idx in df.index
    ]
    tick_step = max(1, len(plot_df) // 5)
    tickvals = list(range(0, len(plot_df), tick_step))
    if len(plot_df) - 1 not in tickvals:
        tickvals.append(len(plot_df) - 1)
    ticktext = [hover_labels[i] for i in tickvals]

    fig = go.Figure()
    for col in plot_df.columns:
        fig.add_trace(go.Scatter(
            x=list(range(len(plot_df))),
            y=plot_df[col],
            mode="lines",
            name=col,
            line=dict(color=colors.get(col, "#E2E8F0"), width=2.2),
            connectgaps=True,
            customdata=hover_labels,
            hovertemplate=f"{col}<br>%{{customdata}}<br>%{{y:+.2f}}%<extra></extra>",
        ))

    fig.add_hline(y=0, line_width=1, line_dash="dot", line_color="#475569")
    fig.update_layout(
        title=dict(text=f"Comparativo Intraday | {title}", x=0.01, font=dict(size=15, color="#F8FAFC")),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#07111F",
        font=dict(family='"Roboto Mono", monospace', color="#CBD5E1"),
        margin=dict(l=38, r=18, t=48, b=28),
        height=350,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, font=dict(size=11)),
        xaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, title=None, tickmode="array", tickvals=tickvals, ticktext=ticktext),
        yaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, ticksuffix="%", title="Var. normalizada"),
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def render_terminal_global_currency_performance_chart():
    """Grafico intraday normalizado de moedas no Terminal Global."""
    df = get_terminal_global_line_chart_data(tuple(CURRENCY_PERFORMANCE_GROUP.items()), period="1d", interval="5m")
    if df.empty:
        st.info("Comparativo de moedas indisponivel agora.")
        return

    import plotly.graph_objects as go

    plot_df = df.copy().ffill().dropna(how="any")
    if plot_df.empty:
        plot_df = df.copy().ffill().dropna(how="all")
    if plot_df.empty:
        st.info("Comparativo de moedas sem pontos validos nesta atualizacao.")
        return
    if len(plot_df) < 2:
        st.info("Comparativo de moedas aguardando mais pontos intradiarios.")
        return
    base = 1.0 + (plot_df.iloc[0].astype(float) / 100.0)
    plot_df = (((1.0 + (plot_df.astype(float) / 100.0)).div(base, axis=1)) - 1.0) * 100.0

    hover_labels = [
        idx.strftime("%d/%m %H:%M") if hasattr(idx, "strftime") else str(idx)
        for idx in plot_df.index
    ]
    x_values = list(range(len(plot_df)))
    tick_step = max(1, len(plot_df) // 9)
    tickvals = list(range(0, len(plot_df), tick_step))
    if len(plot_df) - 1 not in tickvals:
        tickvals.append(len(plot_df) - 1)
    ticktext = [hover_labels[i] for i in tickvals]

    fig = go.Figure()
    for col in plot_df.columns:
        color = CURRENCY_PERFORMANCE_COLORS.get(col, "#E2E8F0")
        fig.add_trace(go.Scatter(
            x=x_values,
            y=plot_df[col],
            mode="lines",
            name=col,
            line=dict(color=color, width=2.0),
            connectgaps=True,
            customdata=hover_labels,
            hovertemplate=f"{col}<br>%{{customdata}}<br>%{{y:+.3f}}%<extra></extra>",
        ))
        try:
            valid_series = plot_df[col].dropna()
            last_value = float(valid_series.iloc[-1])
            last_x = int(plot_df.index.get_loc(valid_series.index[-1]))
            fig.add_annotation(
                x=last_x,
                y=last_value,
                text=f"{col} {last_value:+.2f}%",
                showarrow=False,
                xanchor="left",
                xshift=8,
                font=dict(size=10, color="#FFFFFF"),
                bgcolor=color,
                bordercolor=color,
                borderpad=3,
            )
        except Exception:
            continue

    fig.add_hline(y=0, line_width=1, line_dash="dot", line_color="#94A3B8", opacity=0.75)
    fig.update_layout(
        title=dict(text="Intraday Performance | Moedas desde 0%", x=0.01, font=dict(size=16, color="#F8FAFC")),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#111821",
        font=dict(family='"Roboto Mono", monospace', color="#CBD5E1"),
        margin=dict(l=46, r=116, t=54, b=44),
        height=430,
        hovermode="x unified",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=10),
            bgcolor="rgba(0,0,0,0)",
        ),
        xaxis=dict(
            showgrid=True,
            gridcolor="#1F2937",
            zeroline=False,
            title=None,
            tickmode="array",
            tickvals=tickvals,
            ticktext=ticktext,
            tickfont=dict(size=10),
        ),
        yaxis=dict(
            showgrid=True,
            gridcolor="#1F2937",
            zeroline=False,
            ticksuffix="%",
            title="Var. normalizada",
            tickformat="+.2f",
            side="right",
        ),
    )
    st.plotly_chart(
        fig,
        use_container_width=True,
        config={
            "displayModeBar": False,
            "displaylogo": False,
        },
    )


def _fx_strength_from_returns(returns: dict) -> dict:
    strength, coverage = currency_strength_from_pair_returns(
        returns,
        {pair: (meta["base"], meta["quote"]) for pair, meta in FX_COMMAND_PAIR_META.items()},
    )
    return (
        {currency: strength.get(currency, 0.0) for currency in FX_COMMAND_CURRENCIES},
        {currency: coverage.get(currency, 0) for currency in FX_COMMAND_CURRENCIES},
    )


def _fx_returns_for_lookback(df: pd.DataFrame, bars: int | None) -> dict:
    if df.empty:
        return {}
    values = {}
    for col in df.columns:
        observed = pd.to_numeric(df[col], errors="coerce").dropna()
        if len(observed) < 2:
            continue
        start = 0 if bars is None or len(observed) <= bars else -bars - 1
        try:
            values[col] = float(observed.iloc[-1]) - float(observed.iloc[start])
        except (TypeError, ValueError):
            continue
    return values


def _fx_extract_global_item(global_data: dict | None, names: list[str]) -> dict:
    if not isinstance(global_data, dict):
        return {}
    lowered = [name.lower() for name in names]
    categories = global_data.get("categories", global_data)
    if not isinstance(categories, dict):
        return {}
    for rows in categories.values():
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            candidates = [
                str(item.get("name") or ""),
                str(item.get("symbol") or ""),
                str(item.get("ticker") or ""),
                str(item.get("label") or ""),
            ]
            joined = " ".join(candidates).lower()
            if any(name in joined for name in lowered):
                return item
    return {}


def _fx_float(value, default=0.0):
    try:
        if value in (None, "", "---"):
            return default
        if isinstance(value, str):
            value = value.replace("%", "").replace(",", ".")
        return float(value)
    except (TypeError, ValueError):
        return default


def _fx_optional_float(value):
    if value in (None, "", "---"):
        return None
    try:
        number = _fx_float(value, default=None)
        return number if number is not None and math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _extended_market_rows(global_data: dict | None, symbols: set[str] | None = None) -> list[dict]:
    """Return current pre/post-market moves without mixing them into regular returns."""
    if not isinstance(global_data, dict):
        return []
    categories = global_data.get("categories", global_data)
    if not isinstance(categories, dict):
        return []
    wanted = {str(symbol).upper() for symbol in symbols} if symbols else None
    rows = []
    for category, assets in categories.items():
        if not isinstance(assets, list):
            continue
        for item in assets:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or item.get("source_symbol") or "").upper()
            state = str(item.get("market_state") or "").upper()
            if not symbol or state not in {"PRE", "POST"} or (wanted is not None and symbol not in wanted):
                continue
            try:
                change = float(item.get("extended_change"))
                price = float(item.get("extended_price"))
            except (TypeError, ValueError):
                continue
            rows.append({
                "symbol": symbol,
                "name": str(item.get("name") or symbol),
                "asset_class": str(category),
                "session": state,
                "price": price,
                "change": change,
                "timestamp": item.get("extended_timestamp"),
                "alert": abs(change) >= 1.0,
            })
    return sorted(rows, key=lambda row: abs(row["change"]), reverse=True)


@st.cache_data(ttl=1800, show_spinner=False)
def get_us02y_quote_cached():
    try:
        from execution.fetch_global_markets import _fetch_fred_yield_candidate
        return _fetch_fred_yield_candidate("US 02Y (Yield)", "FRED:DGS2") or {}
    except Exception:
        return {}


@st.cache_data(ttl=1800, show_spinner=False)
def get_fx_daily_correlation_prices() -> pd.DataFrame:
    """Daily close history used for FX-driver correlations, without forward-filling."""
    try:
        import yfinance as yf

        tickers = {
            **FX_COMMAND_PAIR_MAP,
            "DXY": "DX-Y.NYB",
            "US02Y": "2YY=F",
            "VIX": "^VIX",
            "SPX": "^GSPC",
            "WTI": "CL=F",
            "COPPER": "HG=F",
        }
        raw = yf.download(
            list(tickers.values()),
            period="1y",
            interval="1d",
            group_by="ticker",
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=8,
        )
        if raw is None or raw.empty:
            return pd.DataFrame()

        series = {}
        for label, ticker in tickers.items():
            try:
                if isinstance(raw.columns, pd.MultiIndex):
                    if ticker in set(raw.columns.get_level_values(0)):
                        close = raw[ticker]["Close"]
                    elif "Close" in set(raw.columns.get_level_values(0)) and ticker in raw["Close"].columns:
                        close = raw["Close"][ticker]
                    else:
                        continue
                else:
                    close = raw["Close"] if len(tickers) == 1 and "Close" in raw.columns else None
                if close is not None and not close.dropna().empty:
                    series[label] = pd.to_numeric(close, errors="coerce")
            except Exception:
                continue
        return pd.DataFrame(series).sort_index().dropna(how="all")
    except Exception:
        return pd.DataFrame()


def _fx_rate_change(item: dict) -> float:
    return _fx_float(item.get("change_bps"), _fx_float(item.get("change")))


def _fx_driver_alignment(pair: str, ret: float, dxy_change: float, us02y_change: float, us10y_change: float, vix_change: float, spx_change: float) -> tuple[float, str, str]:
    pair = str(pair).upper()
    signals = []
    score = 0.0

    if FX_COMMAND_PAIR_GROUPS.get(pair) == "Emergentes":
        if spx_change > 0 and vix_change < 0 and ret < 0:
            score += 0.6
            signals.append("risk-on favorece moeda emergente")
        elif spx_change < 0 and vix_change > 0 and ret > 0:
            score += 0.6
            signals.append("risk-off pressiona moeda emergente")
        else:
            signals.append("risco global sem confirmação")
        return score, " | ".join(signals), "risco global; fatores locais não medidos"

    if FX_COMMAND_PAIR_GROUPS.get(pair) == "Crosses":
        if pair == "AUDJPY" and spx_change > 0 and vix_change < 0 and ret > 0:
            score += 0.6
            signals.append("risk-on confirma AUD/JPY")
        elif pair == "AUDJPY" and spx_change < 0 and vix_change > 0 and ret < 0:
            score += 0.6
            signals.append("risk-off confirma AUD/JPY")
        else:
            signals.append("cross sem USD; risco só contextual")
        return score, " | ".join(signals), "risco" if score else "força relativa"

    if pair in {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"}:
        if dxy_change < -0.05 and ret > 0:
            score += 1.0
            signals.append("DXY confirma")
        elif dxy_change > 0.05 and ret < 0:
            score += 1.0
            signals.append("DXY confirma")
        elif abs(dxy_change) > 0.05:
            signals.append("DXY diverge")
    else:
        if dxy_change > 0.05 and ret > 0:
            score += 1.0
            signals.append("DXY confirma")
        elif dxy_change < -0.05 and ret < 0:
            score += 1.0
            signals.append("DXY confirma")
        elif abs(dxy_change) > 0.05:
            signals.append("DXY diverge")

    rates_proxy = us02y_change if abs(us02y_change) > 0 else us10y_change
    if pair in {"USDJPY", "USDCHF", "USDCAD"}:
        if rates_proxy > 0.05 and ret > 0:
            score += 0.8
            signals.append("rates confirma")
        elif rates_proxy < -0.05 and ret < 0:
            score += 0.8
            signals.append("rates confirma")
        elif abs(rates_proxy) > 0.05:
            signals.append("rates diverge")
    elif pair in {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"}:
        if rates_proxy < -0.05 and ret > 0:
            score += 0.8
            signals.append("rates confirma")
        elif rates_proxy > 0.05 and ret < 0:
            score += 0.8
            signals.append("rates confirma")
        elif abs(rates_proxy) > 0.05:
            signals.append("rates diverge")

    if pair in {"AUDUSD", "NZDUSD"}:
        if spx_change > 0 and vix_change <= 0 and ret > 0:
            score += 0.6
            signals.append("risk-on confirma")
        elif spx_change < 0 and vix_change > 0 and ret < 0:
            score += 0.6
            signals.append("risk-off confirma")
    label = " | ".join(signals[:3]) if signals else "sem driver forte"
    dominant = "USD/rates" if any("DXY" in s or "rates" in s for s in signals) else ("risco" if signals else "tecnico")
    return score, label, dominant


def _fx_correlation_rows(pair_df: pd.DataFrame, driver_df: pd.DataFrame | None = None) -> list[dict]:
    return build_fx_intraday_correlation_rows(
        pair_df,
        driver_df,
        pairs=list(FX_COMMAND_PAIR_MAP),
        inverse_pairs={"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"},
        inverse_drivers={"DXY", "US02Y", "US10Y"},
        expected_relations=FX_COMMAND_INTRADAY_EXPECTED,
    )


@st.cache_data(ttl=5, show_spinner=False)
def get_fx_command_center_data():
    pair_df = get_terminal_global_line_chart_data(tuple(FX_COMMAND_PAIR_MAP.items()), period="1d", interval="5m", forward_fill=False)
    if pair_df.empty:
        return {"error": "Sem dados intradiarios FX nesta atualizacao."}

    pair_df = pair_df.dropna(how="all")
    global_data = get_global_markets_data()
    dxy_item = _fx_extract_global_item(global_data, ["dxy", "dolar index", "dólar index"])
    vix_item = _fx_extract_global_item(global_data, ["vix"])
    spx_item = _fx_extract_global_item(global_data, ["s&p 500", "sp 500"])
    us02y_item = _fx_extract_global_item(global_data, ["us 02y", "us02y", "fred:dgs2"])
    if not us02y_item:
        us02y_item = get_us02y_quote_cached()
    us10y_item = _fx_extract_global_item(global_data, ["us 10y", "10y"])
    us30y_item = _fx_extract_global_item(global_data, ["us 30y", "30y"])
    brent_item = _fx_extract_global_item(global_data, ["brent"])
    gold_item = _fx_extract_global_item(global_data, ["gold", "ouro"])

    dxy_raw_change = _fx_optional_float(dxy_item.get("change"))
    vix_raw_change = _fx_optional_float(vix_item.get("change"))
    spx_raw_change = _fx_optional_float(spx_item.get("change"))
    us02y_raw_change = _fx_optional_float(us02y_item.get("change_bps", us02y_item.get("change")))
    us10y_raw_change = _fx_optional_float(us10y_item.get("change"))
    us30y_raw_change = _fx_optional_float(us30y_item.get("change"))
    dxy_change = dxy_raw_change if dxy_raw_change is not None else 0.0
    vix_change = vix_raw_change if vix_raw_change is not None else 0.0
    spx_change = spx_raw_change if spx_raw_change is not None else 0.0
    us02y_change = us02y_raw_change if us02y_raw_change is not None else 0.0
    us10y_change = us10y_raw_change if us10y_raw_change is not None else 0.0
    us30y_change = us30y_raw_change if us30y_raw_change is not None else 0.0
    brent_change = _fx_float(brent_item.get("change"))
    gold_change = _fx_float(gold_item.get("change"))
    extended_risk = _extended_market_rows(
        global_data,
        {"SPY", "EWZ", "EEM", "PBR", "VALE", "ITUB", "BBD", "EWZS", "BDORY"},
    )
    driver_df = get_terminal_global_line_chart_data(
        tuple({
            "DXY": "DX-Y.NYB",
            "US02Y": "2YY=F",
            "US10Y": "^TNX",
            "VIX": "^VIX",
            "SPX": "^GSPC",
        }.items()),
        period="1d",
        interval="5m",
        forward_fill=False,
    )
    common_intraday_index = pair_df.index.intersection(driver_df.index) if not driver_df.empty else pd.Index([])
    driver_intraday_returns = {}
    pair_intraday_returns = latest_returns = _fx_returns_for_lookback(pair_df, None)
    synchronized_points = 0
    if len(common_intraday_index) >= 6:
        pair_intraday_returns = _fx_returns_for_lookback(pair_df.loc[common_intraday_index], None)
        driver_intraday_returns = _fx_returns_for_lookback(driver_df.loc[common_intraday_index], None)
        synchronized_points = len(common_intraday_index)

    core_pair_names = {pair for pair in FX_COMMAND_PAIR_GROUPS if FX_COMMAND_PAIR_GROUPS[pair] != "Emergentes"}
    emerging_pair_names = set(FX_COMMAND_PAIR_GROUPS) - core_pair_names
    core_pair_returns = {pair: value for pair, value in latest_returns.items() if pair in core_pair_names}
    emerging_pair_returns = {pair: value for pair, value in latest_returns.items() if pair in emerging_pair_names}
    strength, strength_coverage = _fx_strength_from_returns(core_pair_returns)
    emerging_strength, emerging_strength_coverage = _fx_strength_from_returns(emerging_pair_returns)
    mtf, mtf_coverage = {}, {}
    for horizon, bars in (("15m", 3), ("1H", 12), ("4H", 48)):
        horizon_returns = _fx_returns_for_lookback(pair_df, bars)
        horizon_returns = {pair: value for pair, value in horizon_returns.items() if pair in core_pair_names}
        mtf[horizon], mtf_coverage[horizon] = _fx_strength_from_returns(horizon_returns)
    mtf["Dia"], mtf_coverage["Dia"] = strength, strength_coverage

    rows = []
    for pair, ticker, base, quote in FX_COMMAND_PAIRS:
        if pair not in pair_df.columns:
            continue
        group = FX_COMMAND_PAIR_GROUPS[pair]
        pair_strength = emerging_strength if group == "Emergentes" else strength
        pair_strength_coverage = emerging_strength_coverage if group == "Emergentes" else strength_coverage
        if not pair_strength_coverage.get(base) or not pair_strength_coverage.get(quote):
            continue
        pair_series = pair_df[pair].dropna()
        if pair_series.empty:
            continue
        ret = float(pair_intraday_returns.get(pair, pair_series.iloc[-1]))
        spread = float(pair_strength[base] - pair_strength[quote])
        direction = "LONG" if spread >= 0 else "SHORT"
        aligned = (ret >= 0 and direction == "LONG") or (ret <= 0 and direction == "SHORT")
        driver_score, driver_label, dominant_driver = _fx_driver_alignment(
            pair,
            pair_intraday_returns.get(pair, ret),
            driver_intraday_returns.get("DXY", 0.0),
            driver_intraday_returns.get("US02Y", 0.0),
            driver_intraday_returns.get("US10Y", 0.0),
            driver_intraday_returns.get("VIX", 0.0),
            driver_intraday_returns.get("SPX", 0.0),
        )
        momentum_score = min(100.0, abs(ret) * 450.0)
        alignment_score = 100.0 if aligned else 35.0
        driver_points = min(100.0, driver_score * 38.0)
        volatility_score = min(100.0, float(pair_series.diff().dropna().std() or 0.0) * 650.0)
        score = min(100.0, (abs(spread) * 0.36) + (momentum_score * 0.18) + (alignment_score * 0.13) + (driver_points * 0.26) + (volatility_score * 0.03))
        base_score = float(pair_strength.get(base, 0.0))
        quote_score = float(pair_strength.get(quote, 0.0))
        driver_count = 1
        driver_count += 1 if abs(spread) >= 45 else 0
        driver_count += 1 if aligned else 0
        driver_count += 1 if abs(ret) >= 0.10 else 0
        driver_count += 1 if driver_score >= 1.0 else 0
        thesis = (
            f"{base} {base_score:+.0f} vs {quote} {quote_score:+.0f}; "
            f"momentum {'confirma' if aligned else 'diverge'}; "
            f"{driver_label}."
        )
        rows.append({
            "Par": pair,
            "Grupo": group,
            "Risco": "Elevado; spread/liquidez não medidos" if group == "Emergentes" else ("Volatilidade estrutural alta; custo não medido" if pair in {"GBPJPY", "AUDJPY"} else "Padrão"),
            "Direcao": direction,
            "Base": base,
            "Quote": quote,
            "Spread": round(spread, 1),
            "Momentum %": round(ret, 3),
            "Driver dominante": dominant_driver,
            "Correlação esperada": FX_COMMAND_DIRECT_DRIVERS.get(pair, "---"),
            "Drivers": f"{driver_count}/5",
            "Score": round(score, 1),
            "Alinhado": "Sim" if aligned else "Divergente",
            "Tese": thesis,
        })

    opportunities = sorted(rows, key=lambda item: item["Score"], reverse=True)
    correlations = _fx_correlation_rows(pair_df, driver_df)
    try:
        macro_correlations = build_fx_macro_correlation_rows(get_fx_daily_correlation_prices())
    except Exception:
        macro_correlations = []

    usd_score = float(strength.get("USD", 0.0))
    usd_bias = ("BULLISH" if usd_score >= 25 else ("BEARISH" if usd_score <= -25 else "NEUTRO")) if strength_coverage.get("USD") else "DADOS INSUFICIENTES"
    aligned_spx = driver_intraday_returns.get("SPX") if synchronized_points >= 6 else None
    aligned_vix = driver_intraday_returns.get("VIX") if synchronized_points >= 6 else None
    aligned_dxy = driver_intraday_returns.get("DXY") if synchronized_points >= 6 else None
    risk_bias = "RISK-ON" if aligned_spx is not None and aligned_vix is not None and aligned_spx > 0 and aligned_vix < 0 else (
        "RISK-OFF" if aligned_spx is not None and aligned_vix is not None and aligned_spx < 0 and aligned_vix > 0 else (
            "MISTO" if aligned_spx is not None and aligned_vix is not None else "DADOS INSUFICIENTES"
        )
    )
    rates_driver = driver_intraday_returns.get("US02Y") if synchronized_points >= 6 else None
    if rates_driver is None and synchronized_points >= 6:
        rates_driver = driver_intraday_returns.get("US10Y")
    rates_bias = "DADOS INSUFICIENTES" if rates_driver is None else ("RISING" if rates_driver > 0 else ("FALLING" if rates_driver < 0 else "NEUTRO"))
    intraday_us02y = driver_intraday_returns.get("US02Y") if synchronized_points >= 6 else None
    intraday_us10y = driver_intraday_returns.get("US10Y") if synchronized_points >= 6 else None
    treasuries_bias = "DADOS INSUFICIENTES" if intraday_us02y is None or intraday_us10y is None else (
        "BEAR STEEP/HAWK" if (intraday_us02y > 0 and intraday_us10y > 0) else ("BULLISH RATES" if (intraday_us02y < 0 and intraday_us10y < 0) else "MISTO")
    )

    covered_strength = {currency: value for currency, value in strength.items() if strength_coverage.get(currency, 0)}
    strongest = max(covered_strength.items(), key=lambda item: item[1])[0] if covered_strength else "---"
    weakest = min(covered_strength.items(), key=lambda item: item[1])[0] if covered_strength else "---"
    core_opportunities = [row for row in opportunities if row["Grupo"] != "Emergentes"]
    emerging_opportunities = [row for row in opportunities if row["Grupo"] == "Emergentes"]
    top_pair = core_opportunities[0] if core_opportunities else {}
    divergence_pairs = [row for row in core_opportunities if row.get("Alinhado") == "Divergente"]
    market_brief = build_fx_market_brief(
        strength,
        strength_coverage,
        dxy_change=aligned_dxy,
        spx_change=aligned_spx,
        vix_change=aligned_vix,
        best_pair=top_pair,
        divergent_pairs=divergence_pairs,
    )
    summary = (
        f"Força relativa no recorte: {strongest} ({strength.get(strongest, 0):+.0f}) vs {weakest} ({strength.get(weakest, 0):+.0f}); "
        f"{len(core_pair_returns)}/{len(core_pair_names)} pares principais/crosses com dados; "
        f"emergentes {len(emerging_pair_returns)}/{len(emerging_pair_names)}. "
        if covered_strength else "Dados insuficientes para ranquear moedas: nenhum par com cotação válida. "
    )
    summary += f"USD {usd_bias.lower()}; risco {risk_bias.lower()}; juros EUA {rates_bias.lower()}. "
    summary += f"Par com maior score relativo: {top_pair.get('Direcao', '---')} {top_pair.get('Par', '---')}." if top_pair else "Scanner sem pares com cobertura suficiente."

    quote_quality = []
    for label, item in (("DXY", dxy_item), ("VIX", vix_item), ("S&P 500", spx_item), ("US02Y", us02y_item), ("US10Y", us10y_item), ("US30Y", us30y_item), ("Brent", brent_item), ("Ouro", gold_item)):
        if not isinstance(item, dict) or not item:
            quote_quality.append({"Driver": label, "Fonte": "indisponível", "Observado": "—", "Qualidade": "sem cotação"})
            continue
        freshness, state = quote_freshness_label(item)
        quote_quality.append({
            "Driver": label,
            "Fonte": str(item.get("source") or "fonte não identificada"),
            "Observado": str(item.get("source_timestamp") or item.get("updated_at") or "horário desconhecido"),
            "Qualidade": "fresco" if state == "fresh" else ("atrasado" if state == "stale" else "horário desconhecido"),
            "Detalhe": freshness,
        })
    latest_bar = pair_df.dropna(how="all").index[-1]
    for pair, ticker, base, quote in FX_COMMAND_PAIRS:
        if pair not in pair_df.columns:
            quote_quality.append({
                "Driver": pair,
                "Grupo": FX_COMMAND_PAIR_GROUPS[pair],
                "Fonte": "Yahoo Finance",
                "Símbolo": ticker,
                "Observado": "—",
                "Qualidade": "sem candles",
                "Detalhe": f"{base}/{quote}; não entra nos rankings.",
            })
            continue
        observed = pair_df[pair].dropna()
        quote_quality.append({
            "Driver": pair,
            "Grupo": FX_COMMAND_PAIR_GROUPS[pair],
            "Fonte": "Yahoo Finance",
            "Símbolo": ticker,
            "Observado": str(observed.index[-1]) if not observed.empty else "—",
            "Qualidade": f"{len(observed)} candles 5m" if not observed.empty else "sem candles",
            "Detalhe": "Cotação indicativa; spread, profundidade e liquidez não disponíveis." if FX_COMMAND_PAIR_GROUPS[pair] == "Emergentes" else "Histórico intradiário; timestamps sem preenchimento entre pares.",
        })
    quote_quality.insert(0, {
        "Driver": "FX Yahoo Finance",
        "Fonte": "Yahoo Finance",
        "Observado": str(latest_bar),
        "Qualidade": f"{len(latest_returns)}/{len(FX_COMMAND_PAIR_MAP)} pares válidos",
        "Detalhe": "Candles de 5 min; timestamps sem preenchimento entre símbolos" + (f"; {synchronized_points} horários sincronizados com drivers" if synchronized_points else "; sem janela sincronizada com drivers"),
    })

    return {
        "updated_at": datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m-%d %H:%M:%S"),
        "pair_df": pair_df,
        "strength": strength,
        "strength_coverage": strength_coverage,
        "emerging_strength": emerging_strength,
        "emerging_strength_coverage": emerging_strength_coverage,
        "mtf": mtf,
        "mtf_coverage": mtf_coverage,
        "opportunities": opportunities,
        "core_opportunities": core_opportunities,
        "emerging_opportunities": emerging_opportunities,
        "best_expression": top_pair,
        "correlations": correlations,
        "macro_correlations": macro_correlations,
        "quote_quality": quote_quality,
        "market_brief": market_brief,
        "extended_risk": extended_risk,
        "regime": {
            "USD": usd_bias,
            "RISK": risk_bias,
            "RATES": rates_bias,
            "TREASURIES": treasuries_bias,
            "DXY": dxy_change,
            "DXY_AVAILABLE": dxy_raw_change is not None,
            "VIX": vix_change,
            "VIX_AVAILABLE": vix_raw_change is not None,
            "SPX": spx_change,
            "SPX_AVAILABLE": spx_raw_change is not None,
            "US02Y": us02y_change,
            "US02Y_AVAILABLE": us02y_raw_change is not None,
            "US10Y": us10y_change,
            "US10Y_AVAILABLE": us10y_raw_change is not None,
            "US30Y": us30y_change,
            "US30Y_AVAILABLE": us30y_raw_change is not None,
            "BRENT": brent_change,
            "BRENT_AVAILABLE": bool(brent_item) and _fx_optional_float(brent_item.get("change")) is not None,
            "GOLD": gold_change,
            "GOLD_AVAILABLE": bool(gold_item) and _fx_optional_float(gold_item.get("change")) is not None,
            "summary": summary,
            "policy_spread_note": "Diferenciais Fed–BCE/BoE/BoJ/BoC/RBA/RBNZ não calculados: séries estrangeiras comparáveis não estão disponíveis neste painel. US02Y é apenas proxy de juros dos EUA.",
        },
    }


def render_fx_command_center():
    st.markdown("## FX COMMAND CENTER")
    st.caption("Majors FX, DXY, US02Y/US10Y, treasuries e correlacoes intradiarias | dados do dashboard + yfinance/cache")
    render_live_market_context("Fatores globais ao vivo", (
        ("USD/BRL", ("BRL=X", "USDBRL"), "price"),
        ("DXY", ("DX-Y.NYB", "DXY (Dólar Index)"), "price"),
        ("S&P 500", ("^GSPC", "S&P 500"), "price"),
        ("Treasury 2Y", ("FRED:DGS2", "US 02Y (Yield)", "US02Y"), "yield"),
    ))
    data = get_fx_command_center_data()
    if data.get("error"):
        st.info(data["error"])
        return

    strength = data["strength"]
    regime = data["regime"]
    opportunities = data["opportunities"]
    correlations = data.get("correlations", [])
    updated = html.escape(str(data.get("updated_at", "---")))
    strength_coverage = data.get("strength_coverage", {})
    covered_strength = {currency: value for currency, value in strength.items() if strength_coverage.get(currency, 0)}
    if covered_strength:
        strongest, strongest_score = max(covered_strength.items(), key=lambda item: item[1])
        weakest, weakest_score = min(covered_strength.items(), key=lambda item: item[1])
    else:
        strongest = weakest = "---"
        strongest_score = weakest_score = 0.0
    best = data.get("best_expression") or {}
    best_direction = html.escape(str(best.get("Direcao", "---")))
    best_pair = html.escape(str(best.get("Par", "---")))
    best_score = html.escape(str(best.get("Score", "---")))
    best_drivers = html.escape(str(best.get("Drivers", "---")))
    best_thesis = html.escape(str(best.get("Tese", "Aguardando pares validos.")))

    st.markdown(
        textwrap.dedent(f"""
        <style>
          .fxcc-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin:10px 0 14px; }}
          .fxcc-card {{ border:1px solid #243244; border-radius:8px; padding:12px; background:#0B1220; min-height:74px; }}
          .fxcc-card span {{ display:block; color:#94A3B8; font-size:.68rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase; }}
          .fxcc-card strong {{ display:block; color:#F8FAFC; font-size:1.25rem; font-weight:950; margin-top:5px; }}
          .fxcc-summary {{ border:1px solid #1E3A5F; border-radius:8px; padding:12px 14px; background:#07111F; color:#CBD5E1; font-size:.9rem; font-weight:800; margin-bottom:14px; }}
          .fxcc-best {{ display:grid; grid-template-columns:1.1fr .9fr 1.4fr; gap:10px; margin:10px 0 14px; }}
          .fxcc-best-box {{ border:1px solid #334155; border-radius:8px; padding:12px 14px; background:linear-gradient(180deg,#0B1220,#07111F); }}
          .fxcc-best-box span {{ color:#94A3B8; font-size:.68rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase; }}
          .fxcc-best-box strong {{ display:block; color:#F8FAFC; font-size:1.35rem; font-weight:950; margin-top:5px; }}
          .fxcc-best-box small {{ display:block; color:#CBD5E1; font-size:.76rem; font-weight:800; margin-top:5px; line-height:1.35; }}
          @media(max-width:900px) {{ .fxcc-grid {{ grid-template-columns:1fr 1fr; }} }}
          @media(max-width:900px) {{ .fxcc-best {{ grid-template-columns:1fr; }} }}
        </style>
        <div class="fxcc-best">
          <div class="fxcc-best-box"><span>Moeda forte x fraca</span><strong>{html.escape(str(strongest))} {strongest_score:+.0f} / {html.escape(str(weakest))} {weakest_score:+.0f}</strong><small>Força principal usa majors + crosses; emergentes ficam separados.</small></div>
          <div class="fxcc-best-box"><span>Best Expression · majors/crosses</span><strong>{best_direction} {best_pair}</strong><small>Score {best_score} | Drivers {best_drivers}</small></div>
          <div class="fxcc-best-box"><span>Tese deterministica</span><strong>{best_pair}</strong><small>{best_thesis}</small></div>
        </div>
        <div class="fxcc-grid">
          <div class="fxcc-card"><span>Dollar Regime</span><strong>{html.escape(str(regime.get("USD", "---")))}</strong></div>
          <div class="fxcc-card"><span>Risk</span><strong>{html.escape(str(regime.get("RISK", "---")))}</strong></div>
          <div class="fxcc-card"><span>Rates</span><strong>{html.escape(str(regime.get("RATES", "---")))}</strong></div>
          <div class="fxcc-card"><span>Treasuries</span><strong>{html.escape(str(regime.get("TREASURIES", "---")))}</strong></div>
        </div>
        <div class="fxcc-summary">{html.escape(str(regime.get("summary", "Sem leitura.")))}<br><span style="color:#64748B; font-size:.72rem;">Atualizado {updated}</span></div>
        """),
        unsafe_allow_html=True,
    )

    brief_cols = st.columns(2)
    for column, title, key in (
        (brief_cols[0], "O que confirma", "confirms"),
        (brief_cols[1], "O que diverge", "divergences"),
    ):
        with column:
            st.markdown(f"#### {title}")
            for point in data.get("market_brief", {}).get(key, []):
                st.markdown(f"- {html.escape(str(point))}")
    if data.get("market_brief", {}).get("notes"):
        st.caption("Dados/limites: " + " · ".join(data["market_brief"]["notes"]))

    col_strength, col_driver_panel = st.columns([0.58, 0.42], gap="medium")
    with col_strength:
        import plotly.graph_objects as go

        strength_items = sorted(covered_strength.items(), key=lambda item: item[1])
        if not strength_items:
            st.info("Força cambial indisponível: nenhum par com observação válida.")
        else:
            colors = ["#F43F5E" if value < -20 else "#94A3B8" if value < 20 else "#22C55E" for _ccy, value in strength_items]
            fig = go.Figure(go.Bar(
                x=[value for _ccy, value in strength_items],
                y=[ccy for ccy, _value in strength_items],
                orientation="h",
                marker_color=colors,
                text=[f"{value:+.0f}" for _ccy, value in strength_items],
                customdata=[strength_coverage.get(ccy, 0) for ccy, _value in strength_items],
                textposition="outside",
                hovertemplate="%{y}: %{x:+.1f} | pares observados: %{customdata}<extra></extra>",
            ))
            fig.add_vline(x=0, line_width=1, line_dash="dot", line_color="#94A3B8")
            fig.update_layout(
                title=dict(text="Currency Strength", x=0.01, font=dict(size=15, color="#F8FAFC")),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="#07111F",
                font=dict(family='"Roboto Mono", monospace', color="#CBD5E1"),
                margin=dict(l=45, r=42, t=44, b=24),
                height=360,
                xaxis=dict(range=[-115, 115], showgrid=True, gridcolor="#172338", zeroline=False),
                yaxis=dict(showgrid=False),
                showlegend=False,
            )
            st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    with col_driver_panel:
        st.markdown("#### Dollar / Rates Drivers")
        drivers = [
            ("DXY", "DXY", regime.get("DXY"), "%"),
            ("VIX", "VIX", regime.get("VIX"), "%"),
            ("S&P 500", "SPX", regime.get("SPX"), "%"),
            ("US02Y", "US02Y", regime.get("US02Y"), "bps"),
            ("US10Y", "US10Y", regime.get("US10Y"), "%"),
            ("US30Y", "US30Y", regime.get("US30Y"), "%"),
        ]
        for label, key, value, unit in drivers:
            available = regime.get(f"{key}_AVAILABLE", False)
            value = _fx_float(value)
            color = "#22C55E" if value > 0 else ("#F43F5E" if value < 0 else "#94A3B8")
            suffix = " bps" if unit == "bps" else "%"
            shown_value = f"{value:+.2f}{suffix}" if available else "—"
            st.markdown(
                f"<div style='display:flex; justify-content:space-between; border:1px solid #243244; border-radius:8px; padding:10px 12px; background:#0B1220; margin-bottom:8px;'><span style='color:#CBD5E1; font-weight:900;'>{html.escape(label)}</span><b style='color:{color};'>{shown_value}</b></div>",
                unsafe_allow_html=True,
            )

        st.markdown("#### Indirect Drivers")
        indirect = [
            ("Brent", "BRENT", regime.get("BRENT"), "CAD"),
            ("Gold", "GOLD", regime.get("GOLD"), "CHF/AUD"),
        ]
        for label, key, value, impacted in indirect:
            value = _fx_float(value)
            color = "#22C55E" if value > 0 else ("#F43F5E" if value < 0 else "#94A3B8")
            shown_value = f"{value:+.2f}%" if regime.get(f"{key}_AVAILABLE") else "—"
            st.markdown(
                f"<div style='display:flex; justify-content:space-between; border:1px solid #243244; border-radius:8px; padding:9px 12px; background:#07111F; margin-bottom:8px;'><span style='color:#CBD5E1; font-weight:900;'>{html.escape(label)} <small style='color:#64748B;'>→ {html.escape(impacted)}</small></span><b style='color:{color};'>{shown_value}</b></div>",
                unsafe_allow_html=True,
            )

        extended_risk = data.get("extended_risk", [])
        if extended_risk:
            session_label = "Pre-market" if extended_risk[0].get("session") == "PRE" else "After-market"
            st.markdown(f"#### {session_label} Risk Tape")
            for item in extended_risk[:6]:
                value = _fx_float(item.get("change"))
                color = "#22C55E" if value > 0 else ("#F43F5E" if value < 0 else "#94A3B8")
                alert = " GAP" if item.get("alert") else ""
                st.markdown(
                    f"<div style='display:flex; justify-content:space-between; border:1px solid #243244; border-radius:8px; padding:9px 12px; background:#07111F; margin-bottom:8px;'><span style='color:#CBD5E1; font-weight:900;'>{html.escape(str(item.get('symbol')))}<small style='color:#F59E0B;'>{alert}</small></span><b style='color:{color};'>{value:+.2f}%</b></div>",
                    unsafe_allow_html=True,
                )

    mtf_rows = []
    for currency in FX_COMMAND_CORE_CURRENCIES:
        row = {"Moeda": currency}
        for horizon in ["15m", "1H", "4H", "Dia"]:
            coverage = data.get("mtf_coverage", {}).get(horizon, {}).get(currency, 0)
            row[horizon] = round(float(data["mtf"].get(horizon, {}).get(currency, 0.0)), 1) if coverage else "—"
        day_coverage = data.get("mtf_coverage", {}).get("Dia", {}).get(currency, 0)
        row["Pares"] = f"{day_coverage}" if day_coverage else "sem dados"
        mtf_rows.append(row)
    mtf_df = pd.DataFrame(mtf_rows)
    mtf_df["_sort"] = pd.to_numeric(mtf_df["Dia"], errors="coerce")
    mtf_df = mtf_df.sort_values("_sort", ascending=False, na_position="last").drop(columns="_sort")
    st.markdown("#### Multi-timeframe Strength")
    st.dataframe(mtf_df, use_container_width=True, hide_index=True, height=230)

    emerging_rows = []
    for currency in ("BRL", "MXN", "ZAR", "TRY"):
        count = data.get("emerging_strength_coverage", {}).get(currency, 0)
        score = data.get("emerging_strength", {}).get(currency)
        emerging_rows.append({"Moeda": currency, "Força no grupo EM": round(float(score), 1) if count and score is not None else "—", "Pares observados": count or "sem dados"})
    st.markdown("#### Força relativa · emergentes (escala separada)")
    st.dataframe(pd.DataFrame(emerging_rows), use_container_width=True, hide_index=True, height=190)
    st.caption("A escala de emergentes é calculada separadamente e não altera o ranking principal de moedas.")

    render_terminal_global_currency_performance_chart()

    col_opps, col_events = st.columns([0.68, 0.32], gap="medium")
    with col_opps:
        st.markdown("#### FX Pair Scanner")
        st.caption("Score é um ranking heurístico de alinhamento e momentum (0–100), não probabilidade de acerto. Crosses não usam DXY como driver; emergentes têm força relativa isolada.")
        opp_df = pd.DataFrame(opportunities)
        if opp_df.empty:
            st.info("Scanner aguardando pares validos.")
        else:
            display_cols = ["Par", "Direcao", "Score", "Driver dominante", "Drivers", "Spread", "Momentum %", "Risco", "Alinhado", "Tese"]
            tab_majors, tab_crosses, tab_em, tab_div, tab_corr = st.tabs(["Majors", "Crosses sem USD", "Emergentes · alto risco", "Divergencias", "Correlacoes"])
            with tab_majors:
                majors = opp_df[opp_df["Grupo"] == "Majors"]
                if majors.empty:
                    st.caption("Sem candles suficientes para os majors nesta atualização.")
                else:
                    st.dataframe(majors[display_cols], use_container_width=True, hide_index=True, height=360)
            with tab_crosses:
                crosses = opp_df[opp_df["Grupo"] == "Crosses"]
                st.caption("EUR/GBP, EUR/JPY, GBP/JPY e AUD/JPY. GBP/JPY e AUD/JPY têm volatilidade estrutural elevada, mas faixa em pips e custos não são medidos. Não há diferenciais BCE/BoE/BoJ comparáveis; AUD/JPY é apenas proxy contextual de risco.")
                if crosses.empty:
                    st.caption("Sem candles suficientes para os crosses nesta atualização.")
                else:
                    st.dataframe(crosses[display_cols], use_container_width=True, hide_index=True, height=360)
            with tab_em:
                emerging = opp_df[opp_df["Grupo"] == "Emergentes"]
                st.warning("Cotações indicativas do Yahoo. Spread, profundidade, liquidez executável e gaps não são medidos; fatores políticos/monetários locais não entram no score. Não usar este ranking como execução ou recomendação.")
                if emerging.empty:
                    st.caption("Sem candles suficientes; pares fora do ranking até a fonte voltar.")
                else:
                    st.dataframe(emerging[display_cols], use_container_width=True, hide_index=True, height=360)
            with tab_div:
                core_opps_df = opp_df[opp_df["Grupo"] != "Emergentes"]
                divergences = core_opps_df[core_opps_df["Alinhado"] == "Divergente"].sort_values("Score", ascending=False).head(12)
                if divergences.empty:
                    st.caption("Sem divergencias relevantes entre strength e momentum agora.")
                else:
                    st.dataframe(divergences[display_cols], use_container_width=True, hide_index=True, height=360)
            with tab_corr:
                corr_df = pd.DataFrame(correlations)
                if corr_df.empty:
                    st.caption("Correlacoes intradiarias aguardando mais pontos validos.")
                else:
                    st.dataframe(corr_df.head(28), use_container_width=True, hide_index=True, height=360)
                st.markdown("#### Relações macro em 20 e 60 pregões")
                st.caption("Correlação Pearson dos retornos diários sincronizados. Relações de referência são contexto, não causalidade nem sinal de operação; N e último pregão aparecem na tabela.")
                macro_corr_df = pd.DataFrame(data.get("macro_correlations", []))
                if macro_corr_df.empty:
                    st.info("Histórico diário insuficiente para estimar as relações macro (mínimo de 30 observações alinhadas por par).")
                else:
                    st.dataframe(macro_corr_df, use_container_width=True, hide_index=True, height=390)
                st.caption("Participação no volume global de FX não estimada: o dashboard não dispõe de uma fonte consolidada do mercado OTC.")

    with col_events:
        events = get_calendar_data() or []
        today = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m-%d")
        fx_events = [
            event for event in events
            if isinstance(event, dict)
            and str(event.get("date") or "")[:10] == today
            and str(event.get("currency") or event.get("País") or event.get("Pais") or "").upper() in FX_COMMAND_CURRENCIES
        ][:6]
        st.markdown("#### Event Risk")
        if not fx_events:
            st.caption("Sem eventos FX relevantes carregados para hoje.")
        for event in fx_events:
            ccy = html.escape(str(event.get("currency") or event.get("País") or event.get("Pais") or "---"))
            hour = html.escape(str(event.get("time") or "---"))
            name = html.escape(str(event.get("event") or event.get("Evento") or "---"))
            importance = html.escape(str(event.get("importance") or event.get("impact") or "---"))
            st.markdown(
                f"<div style='border-left:3px solid #38BDF8; padding:7px 9px; background:#07111F; margin-bottom:7px;'><b style='color:#F8FAFC;'>{hour} {ccy}</b><br><span style='color:#CBD5E1;'>{name}</span><br><small style='color:#94A3B8;'>{importance}</small></div>",
                unsafe_allow_html=True,
            )

    with st.expander("Qualidade, origem e limitações dos dados", expanded=False):
        quality_df = pd.DataFrame(data.get("quote_quality", []))
        if quality_df.empty:
            st.info("Metadados de fonte e horário indisponíveis nesta atualização.")
        else:
            st.dataframe(quality_df, use_container_width=True, hide_index=True)
        st.caption(regime.get("policy_spread_note", "Diferenciais entre bancos centrais não calculados."))


def render_terminal_global_line_chart():
    col_left, col_mid_left, col_mid_right, col_right = st.columns(4)
    with col_left:
        render_terminal_line_chart_pair(
            "S&P 500 x Brent",
            GLOBAL_LINE_CHART_GROUPS["S&P 500 x Brent"],
            {"S&P 500": "#38BDF8", "Brent": "#F97316"},
        )
    with col_mid_left:
        render_terminal_line_chart_pair(
            "EWZ x USDBRL",
            GLOBAL_LINE_CHART_GROUPS["EWZ x USDBRL"],
            {"EWZ": "#A78BFA", "USDBRL": "#22C55E"},
        )
    with col_mid_right:
        render_terminal_line_chart_pair(
            "6L1 x DXY",
            GLOBAL_LINE_CHART_GROUPS["6L1 x DXY"],
            {"6L1": "#00FFA3", "DXY": "#F8FAFC"},
        )
    with col_right:
        render_terminal_line_chart_pair(
            "ADRs Brasil",
            GLOBAL_LINE_CHART_GROUPS["ADRs Brasil"],
            {
                "PBR": "#22C55E",
                "VALE": "#F97316",
                "ITUB": "#38BDF8",
                "BDORY": "#A78BFA",
                "EWS": "#FACC15",
                "BBD": "#FB7185",
            },
        )


@st.cache_data(ttl=3600, show_spinner=False)
def get_terminal_interest_rate_comparison_data() -> tuple[pd.DataFrame, dict]:
    """Carrega Selic/meta Brasil e Fed Funds em escala regular para comparacao."""
    start_date = (datetime.now() - timedelta(days=365 * 5)).strftime("%Y-%m-%d")
    meta = {"sources": [], "errors": []}
    series = []

    def parse_rate_value(value) -> float | None:
        try:
            if value is None or value is pd.NA:
                return None
            text = str(value).strip().replace("%", "").replace(",", ".")
            num = float(text)
            return num if math.isfinite(num) else None
        except Exception:
            return None

    def constant_rate_series(label: str, value: float, days: int = 365 * 5) -> pd.DataFrame:
        end = pd.Timestamp(datetime.now().date())
        idx = pd.date_range(end=end, periods=days, freq="D")
        return pd.DataFrame({"date": idx, label: float(value)})

    def tradingeconomics_brazil_interest_rate_api() -> pd.DataFrame:
        api_key = _get_secret_value(
            "TRADING_ECONOMICS_API_KEY",
            "TRADINGECONOMICS_API_KEY",
            "TE_API_KEY",
        )
        if not api_key:
            meta["errors"].append("TradingEconomics API key ausente")
            return pd.DataFrame()

        def parse_rows(rows) -> pd.DataFrame:
            if isinstance(rows, dict):
                rows = rows.get("data") or rows.get("historical") or rows.get("HistoricalData") or [rows]
            if not isinstance(rows, list) or not rows:
                return pd.DataFrame()
            parsed = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                date_value = (
                    row.get("DateTime")
                    or row.get("date")
                    or row.get("Date")
                    or row.get("LatestValueDate")
                    or row.get("LastUpdate")
                )
                rate_value = (
                    row.get("Value")
                    if row.get("Value") is not None
                    else row.get("LatestValue")
                    if row.get("LatestValue") is not None
                    else row.get("Last")
                    if row.get("Last") is not None
                    else row.get("Actual")
                )
                date = pd.to_datetime(date_value, errors="coerce")
                rate = parse_rate_value(rate_value)
                if pd.notna(date) and rate is not None:
                    parsed.append({"date": date, "BRINTR": rate})
            return pd.DataFrame(parsed).dropna() if parsed else pd.DataFrame()

        endpoints = [
            "https://api.tradingeconomics.com/historical/country/brazil/indicator/interest%20rate",
            "https://api.tradingeconomics.com/country/brazil/interest-rate",
        ]
        for endpoint in endpoints:
            try:
                resp = requests.get(endpoint, params={"c": api_key}, timeout=10)
                if not resp.ok:
                    meta["errors"].append(f"TradingEconomics API HTTP {resp.status_code}")
                    continue
                df_api = parse_rows(resp.json())
                if not df_api.empty:
                    return df_api[["date", "BRINTR"]].sort_values("date")
            except Exception as exc:
                meta["errors"].append(f"TradingEconomics API: {exc}")
        return pd.DataFrame()

    def tradingeconomics_brazil_interest_rate() -> float | None:
        try:
            resp = requests.get(
                "https://tradingeconomics.com/brazil/interest-rate",
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=8,
            )
            if not resp.ok:
                meta["errors"].append(f"TradingEconomics HTTP {resp.status_code}")
                return None
            text = resp.text or ""
            import re
            patterns = [
                r"last recorded at\s+([0-9]+(?:\.[0-9]+)?)\s+percent",
                r"BCB Selic Rate</a>\s*</td>\s*<td[^>]*>\s*([0-9]+(?:\.[0-9]+)?)",
                r"Actual\s*</th>.*?<td[^>]*>\s*([0-9]+(?:\.[0-9]+)?)",
            ]
            for pattern in patterns:
                match = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
                if match:
                    return parse_rate_value(match.group(1))
        except Exception as exc:
            meta["errors"].append(f"TradingEconomics: {exc}")
        return None

    try:
        bcb_resp = requests.get(
            "https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados",
            params={"formato": "json", "dataInicial": (datetime.now() - timedelta(days=365 * 5)).strftime("%d/%m/%Y")},
            timeout=8,
        )
        if bcb_resp.ok:
            rows = bcb_resp.json()
            br_df = pd.DataFrame(rows)
            if not br_df.empty and {"data", "valor"}.issubset(br_df.columns):
                br_df["date"] = pd.to_datetime(br_df["data"], format="%d/%m/%Y", errors="coerce")
                br_df["BRINTR"] = pd.to_numeric(br_df["valor"].astype(str).str.replace(",", ".", regex=False), errors="coerce")
                br_df = br_df[["date", "BRINTR"]].dropna()
                if not br_df.empty:
                    series.append(br_df)
                    meta["sources"].append("BCB SGS 432")
        else:
            meta["errors"].append(f"BCB HTTP {bcb_resp.status_code}")
    except Exception as exc:
        meta["errors"].append(f"BCB: {exc}")

    has_brintr = any("BRINTR" in item.columns and item["BRINTR"].notna().any() for item in series)
    if not has_brintr:
        te_api_df = tradingeconomics_brazil_interest_rate_api()
        if not te_api_df.empty:
            series.append(te_api_df)
            meta["sources"].append("Trading Economics API Brazil Interest Rate")
            has_brintr = True

    if not has_brintr:
        te_rate = tradingeconomics_brazil_interest_rate()
        if te_rate is not None:
            series.append(constant_rate_series("BRINTR", te_rate))
            meta["sources"].append("Trading Economics Brazil Interest Rate fallback")
            has_brintr = True

    if not has_brintr:
        try:
            focus_data = fetch_app_state_cached("boletim_focus")
            current_year = str(datetime.now().year)
            selic_value = None
            if isinstance(focus_data, dict):
                selic_node = (focus_data.get("years") or {}).get(current_year, {}).get("Selic")
                if isinstance(selic_node, dict):
                    selic_value = parse_rate_value(selic_node.get("hoje") or selic_node.get("1_sem") or selic_node.get("4_sem"))
            if selic_value is not None:
                series.append(constant_rate_series("BRINTR", selic_value))
                meta["sources"].append("Boletim Focus Selic fallback")
                has_brintr = True
        except Exception as exc:
            meta["errors"].append(f"Focus Selic fallback: {exc}")

    if not has_brintr:
        try:
            regime_data = fetch_app_state_fast("regime_juros")
            if not isinstance(regime_data, dict) and os.path.exists(REGIME_JUROS_SNAPSHOT_PATH):
                with open(REGIME_JUROS_SNAPSHOT_PATH, "r", encoding="utf-8") as fp:
                    regime_data = json.load(fp)
            regime_rate = parse_rate_value((regime_data or {}).get("taxa_sintetica") if isinstance(regime_data, dict) else None)
            if regime_rate is not None:
                series.append(constant_rate_series("BRINTR", regime_rate))
                meta["sources"].append("Regime de Juros taxa sintetica fallback")
                has_brintr = True
        except Exception as exc:
            meta["errors"].append(f"Regime juros fallback: {exc}")

    fred_key = _get_secret_value("FRED_API_KEY", "FRED_KEY")
    if fred_key:
        try:
            fred_resp = requests.get(
                "https://api.stlouisfed.org/fred/series/observations",
                params={
                    "series_id": "DFF",
                    "api_key": fred_key,
                    "file_type": "json",
                    "observation_start": start_date,
                },
                timeout=8,
            )
            if fred_resp.ok:
                observations = fred_resp.json().get("observations", [])
                us_df = pd.DataFrame(observations)
                if not us_df.empty and {"date", "value"}.issubset(us_df.columns):
                    us_df["date"] = pd.to_datetime(us_df["date"], errors="coerce")
                    us_df["USINTR"] = pd.to_numeric(us_df["value"].replace(".", pd.NA), errors="coerce")
                    us_df = us_df[["date", "USINTR"]].dropna()
                    if not us_df.empty:
                        series.append(us_df)
                        meta["sources"].append("FRED DFF")
            else:
                meta["errors"].append(f"FRED HTTP {fred_resp.status_code}")
        except Exception as exc:
            meta["errors"].append(f"FRED: {exc}")
    else:
        meta["errors"].append("FRED_API_KEY ausente")

    if not series:
        return pd.DataFrame(), meta

    df = series[0]
    for item in series[1:]:
        df = pd.merge(df, item, on="date", how="outer")
    df = df.sort_values("date").set_index("date").ffill().dropna(how="all")
    df = df.tail(365 * 5)
    return df, meta


def render_terminal_interest_rate_tv_comparison():
    """Compara taxa de juros Brasil x EUA em escala regular sem depender de embed TradingView."""
    st.markdown("#### Juros oficiais | BRINTR x USINTR")
    st.caption("Escala regular de taxa, sem normalizacao percentual. Fonte: BCB SGS 432 + FRED DFF.")

    df, meta = get_terminal_interest_rate_comparison_data()
    if df.empty:
        st.info("Comparativo BRINTR x USINTR indisponivel agora. Verifique BCB/FRED e tente novamente.")
        return

    import plotly.graph_objects as go

    fig = go.Figure()
    if "BRINTR" in df.columns and df["BRINTR"].notna().any():
        fig.add_trace(go.Scatter(
            x=df.index,
            y=df["BRINTR"],
            mode="lines",
            name="BRINTR / Selic meta",
            line=dict(color="#00FFA3", width=3),
            hovertemplate="BRINTR<br>%{x|%d/%m/%Y}<br>%{y:.2f}%<extra></extra>",
        ))
    if "USINTR" in df.columns and df["USINTR"].notna().any():
        fig.add_trace(go.Scatter(
            x=df.index,
            y=df["USINTR"],
            mode="lines",
            name="USINTR / Fed Funds",
            line=dict(color="#38BDF8", width=3),
            hovertemplate="USINTR<br>%{x|%d/%m/%Y}<br>%{y:.2f}%<extra></extra>",
        ))

    latest = df.ffill().dropna(how="all").tail(1)
    if not latest.empty:
        for col, color, label in (("BRINTR", "#00FFA3", "BR"), ("USINTR", "#38BDF8", "US")):
            value = latest.iloc[0].get(col)
            if pd.notna(value):
                fig.add_annotation(
                    x=latest.index[0],
                    y=float(value),
                    text=f"{label} {float(value):.2f}%",
                    showarrow=False,
                    xanchor="left",
                    xshift=8,
                    font=dict(color=color, size=11),
                    bgcolor="rgba(8,13,24,.88)",
                    bordercolor=color,
                    borderwidth=1,
                )

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#07111F",
        font=dict(family='"Roboto Mono", monospace', color="#CBD5E1"),
        margin=dict(l=42, r=74, t=18, b=32),
        height=430,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, font=dict(size=11)),
        xaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, title=None),
        yaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, ticksuffix="%", title="Taxa oficial"),
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


@st.cache_data(ttl=60, show_spinner=False)
def get_terminal_global_asset_performance_data():
    from execution.global_intraday_performance import fetch_intraday_candles

    return fetch_intraday_candles()


@st.fragment(run_every=15)
def render_terminal_global_asset_performance_chart():
    """Compare exchange candles and fresh WS ticks for global macro assets."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    from execution.global_intraday_performance import (
        INSTRUMENTS,
        apply_latest_websocket_ticks,
        normalize_performance,
    )

    payload = get_terminal_global_asset_performance_data()
    candles = payload.get("candles") if isinstance(payload, dict) else None
    if candles is None or candles.empty:
        st.info("Comparativo intradiário de índices, commodities, dólar e Treasuries indisponível no momento.")
        errors = payload.get("errors", {}) if isinstance(payload, dict) else {}
        if errors:
            st.caption("Falhas das fontes: " + " · ".join(f"{name}: {error}" for name, error in errors.items()))
        return

    tick_ages = {}
    try:
        hub = get_cryptodash_realtime_hub()
        candles, tick_ages = apply_latest_websocket_ticks(candles, hub.latest_quotes())
    except Exception as exc:
        detail = str(exc).replace("\n", " ")[:140]
        st.warning(f"Tick WebSocket indisponível nesta atualização; mantendo candles de 5 min. ({type(exc).__name__}: {detail})")
    normalized = normalize_performance(candles)
    if normalized.empty or len(normalized) < 2:
        st.info("Comparativo aguardando mais candles intradiários válidos das fontes.")
        return

    colors = {
        "S&P 500": "#E5E7EB",
        "Nasdaq 100": "#35C7F3",
        "Ouro": "#F6C945",
        "Petróleo Brent": "#166534",
        "DXY": "#B28DFF",
        "Treasury 2Y": "#FF4D9D",
        "Treasury 10Y": "#00D6A3",
        "Treasury 30Y": "#FF6B6B",
    }
    kinds = {spec["label"]: spec["kind"] for spec in INSTRUMENTS}
    chart_index = pd.DatetimeIndex(normalized.index)
    chart_index = chart_index.tz_localize("UTC") if chart_index.tz is None else chart_index
    chart_index = chart_index.tz_convert("America/Sao_Paulo")
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    for label in normalized.columns:
        values = normalized[label]
        is_yield = kinds.get(label) == "yield"
        valid = values.dropna()
        unit = "%"
        hover = "%{y:+.2f}%<extra></extra>"
        fig.add_trace(
            go.Scatter(
                x=chart_index,
                y=values,
                mode="lines",
                name=label,
                line={"color": colors.get(label, "#CBD5E1"), "width": 2.1, "dash": "dot" if is_yield else "solid"},
                connectgaps=False,
                hovertemplate=f"{label}<br>%{{x|%d/%m %H:%M}}<br>{hover}",
            ),
            secondary_y=is_yield,
        )
        if not valid.empty:
            last_stamp = valid.index[-1]
            last_pos = normalized.index.get_loc(last_stamp)
            fig.add_annotation(
                x=chart_index[last_pos], y=float(valid.iloc[-1]),
                text=f"{label} {float(valid.iloc[-1]):+.1f}{unit}",
                showarrow=False, xanchor="left", xshift=6,
                font={"size": 9, "color": "#F8FAFC"},
                bgcolor=colors.get(label, "#475569"), borderpad=3,
                yref="y2" if is_yield else "y",
            )

    fig.add_hline(y=0, line_width=1, line_dash="dot", line_color="#64748B", opacity=0.75, secondary_y=False)
    fig.add_hline(y=0, line_width=1, line_dash="dot", line_color="#64748B", opacity=0.45, secondary_y=True)
    fig.update_layout(
        title={"text": "Intraday Performance | fatores globais desde 00:00 BRT", "x": 0.01, "font": {"size": 16, "color": "#F8FAFC"}},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#111821",
        font={"family": '"Roboto Mono", monospace', "color": "#CBD5E1"},
        margin={"l": 55, "r": 62, "t": 58, "b": 42}, height=440,
        hovermode="x unified",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1, "font": {"size": 10}},
    )
    fig.update_xaxes(showgrid=True, gridcolor="#1F2937", zeroline=False, title=None)
    fig.update_yaxes(title_text="Variação do preço desde a base (%)", ticksuffix="%", showgrid=True, gridcolor="#1F2937", zeroline=False, secondary_y=False)
    fig.update_yaxes(title_text="Variação relativa do yield (%)", ticksuffix="%", showgrid=False, zeroline=False, secondary_y=True)
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    sources = payload.get("sources", {})
    session_start = payload.get("window_start") or "00:00 BRT"
    session_end = payload.get("window_end") or "agora"
    st.caption(f"Sessão: {session_start} até {session_end} · base de cada série no primeiro candle do dia.")
    source_labels = []
    for spec in INSTRUMENTS:
        label = spec["label"]
        source = sources.get(label)
        if source:
            tick = f"WS {tick_ages[label]}s" if label in tick_ages else "sem tick WS fresco"
            source_labels.append(f"{label}: {source['provider']} · {tick}")
    st.caption("Candles de 5 min via API pública; pontos WS acrescentam apenas o tick mais recente. " + " | ".join(source_labels))
    st.caption("Eixo esquerdo: variação percentual dos preços. Eixo direito: variação percentual relativa de cada yield desde sua base inicial. Os perps de índices/commodities e Treasuries são referências sintéticas, não preços spot nem taxas oficiais.")
    errors = payload.get("errors", {})
    if errors:
        st.warning("Algumas séries não carregaram: " + " · ".join(f"{name}: {error}" for name, error in errors.items()))


@st.cache_data(ttl=120, show_spinner=False)
def get_ewz_vwap_plotly_data():
    try:
        cache_key = "ewz_plotly_ohlcv"
        local_cache_path = os.path.join(LOCAL_TMP_DIR, "ewz_plotly_ohlcv.json")

        def to_float(value):
            try:
                if value is None or value is pd.NA:
                    return None
                numeric = float(value)
                if math.isnan(numeric) or math.isinf(numeric):
                    return None
                return numeric
            except Exception:
                return None

        def normalize_ohlcv_columns(source: pd.DataFrame) -> pd.DataFrame:
            if source is None or source.empty:
                return pd.DataFrame()
            df_norm = source.copy()
            if isinstance(df_norm.columns, pd.MultiIndex):
                df_norm.columns = df_norm.columns.get_level_values(0)
            required_cols = ["High", "Low", "Close"]
            if any(col not in df_norm.columns for col in required_cols):
                return pd.DataFrame()
            if "Volume" not in df_norm.columns:
                df_norm["Volume"] = 0
            return df_norm.dropna(subset=["High", "Low", "Close"]).copy()

        def ohlcv_to_payload(source: pd.DataFrame, source_label: str) -> dict:
            df_payload = normalize_ohlcv_columns(source)
            if df_payload.empty:
                return {}
            idx = pd.to_datetime(df_payload.index)
            if getattr(idx, "tz", None) is None:
                idx = idx.tz_localize("UTC")
            else:
                idx = idx.tz_convert("UTC")
            df_payload.index = idx
            records = []
            for ts, row in df_payload.tail(700).iterrows():
                records.append(
                    {
                        "time": ts.isoformat(),
                        "open": to_float(row.get("Open")),
                        "high": to_float(row.get("High")),
                        "low": to_float(row.get("Low")),
                        "close": to_float(row.get("Close")),
                        "volume": to_float(row.get("Volume")) or 0.0,
                    }
                )
            return {
                "symbol": "EWZ",
                "interval": "5m",
                "source": source_label,
                "updated_at": datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(),
                "records": records,
            }

        def payload_to_ohlcv(payload: Any) -> pd.DataFrame:
            if not isinstance(payload, dict):
                return pd.DataFrame()
            records = payload.get("records") or []
            if not records:
                return pd.DataFrame()
            rows = []
            for item in records:
                try:
                    rows.append(
                        {
                            "time": pd.to_datetime(item.get("time"), utc=True),
                            "Open": to_float(item.get("open")),
                            "High": to_float(item.get("high")),
                            "Low": to_float(item.get("low")),
                            "Close": to_float(item.get("close")),
                            "Volume": to_float(item.get("volume")) or 0.0,
                        }
                    )
                except Exception:
                    continue
            if not rows:
                return pd.DataFrame()
            out = pd.DataFrame(rows).dropna(subset=["time", "High", "Low", "Close"])
            if out.empty:
                return pd.DataFrame()
            return out.set_index("time").sort_index()

        def read_dashboard_ohlcv_cache() -> pd.DataFrame:
            for loader in (
                lambda: fetch_app_state_cached(cache_key),
                lambda: json.load(open(local_cache_path, "r", encoding="utf-8")) if os.path.exists(local_cache_path) else None,
            ):
                try:
                    cached = payload_to_ohlcv(loader())
                    if not cached.empty:
                        return cached
                except Exception:
                    continue
            return pd.DataFrame()

        def write_dashboard_ohlcv_cache(source: pd.DataFrame, source_label: str) -> None:
            payload = ohlcv_to_payload(source, source_label)
            if not payload:
                return
            try:
                os.makedirs(LOCAL_TMP_DIR, exist_ok=True)
                with open(local_cache_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
            except Exception:
                pass
            try:
                sync_app_state_value(cache_key, payload)
            except Exception:
                pass

        def ewz_snapshot_from_dashboard() -> pd.DataFrame:
            try:
                payload = fetch_app_state_cached("mercados_globais") or get_global_markets_data()
                categories = payload.get("categories", {}) if isinstance(payload, dict) else {}
                ewz_item = None
                for items in categories.values():
                    if not isinstance(items, list):
                        continue
                    for item in items:
                        if str(item.get("symbol", "")).upper() == "EWZ" or "EWZ" in str(item.get("name", "")).upper():
                            ewz_item = item
                            break
                    if ewz_item:
                        break
                if not ewz_item:
                    return pd.DataFrame()
                br_tz = ZoneInfo("America/Sao_Paulo")
                source_ts = pd.to_datetime(ewz_item.get("source_timestamp"), utc=True, errors="coerce")
                if pd.isna(source_ts):
                    source_ts = pd.Timestamp(datetime.now(timezone.utc))
                source_ts = source_ts.tz_convert(br_tz)
                session_day = source_ts.date()
                prev_close = to_float(ewz_item.get("prev_close")) or to_float(ewz_item.get("price"))
                low = to_float(ewz_item.get("low")) or prev_close
                high = to_float(ewz_item.get("high")) or prev_close
                price = to_float(ewz_item.get("price")) or prev_close
                points = [
                    (datetime.combine(session_day, datetime.strptime("10:30", "%H:%M").time(), br_tz), prev_close),
                    (datetime.combine(session_day, datetime.strptime("12:30", "%H:%M").time(), br_tz), low),
                    (datetime.combine(session_day, datetime.strptime("15:00", "%H:%M").time(), br_tz), high),
                    (source_ts.to_pydatetime(), price),
                ]
                rows = [
                    {"time": ts, "Open": value, "High": value, "Low": value, "Close": value, "Volume": 0.0}
                    for ts, value in points
                    if value is not None
                ]
                if not rows:
                    return pd.DataFrame()
                return pd.DataFrame(rows).set_index("time").sort_index()
            except Exception:
                return pd.DataFrame()

        def yahoo_chart_dataframe(symbol: str, interval: str, range_value: str, include_prepost: bool = False) -> pd.DataFrame:
            try:
                resp = requests.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                    params={
                        "interval": interval,
                        "range": range_value,
                        "includePrePost": "true" if include_prepost else "false",
                        "events": "history",
                    },
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=12,
                )
                resp.raise_for_status()
                payload = resp.json()
                result = (payload.get("chart", {}).get("result") or [None])[0]
                if not result:
                    return pd.DataFrame()
                timestamps = result.get("timestamp") or []
                quote = ((result.get("indicators", {}) or {}).get("quote") or [{}])[0]
                if not timestamps or not quote:
                    return pd.DataFrame()
                out = pd.DataFrame(
                    {
                        "Open": quote.get("open", []),
                        "High": quote.get("high", []),
                        "Low": quote.get("low", []),
                        "Close": quote.get("close", []),
                        "Volume": quote.get("volume", []),
                    },
                    index=pd.to_datetime(timestamps, unit="s", utc=True),
                )
                return out.dropna(subset=["High", "Low", "Close"])
            except Exception:
                return pd.DataFrame()

        def parse_vendor_values(values, assume_tz: str = "America/New_York") -> pd.DataFrame:
            if not values:
                return pd.DataFrame()
            rows = []
            tzinfo = ZoneInfo(assume_tz)
            for item in values:
                try:
                    raw_time = item.get("datetime") or item.get("time")
                    ts = pd.to_datetime(raw_time, errors="coerce")
                    if pd.isna(ts):
                        continue
                    if ts.tzinfo is None:
                        ts = ts.tz_localize(tzinfo)
                    else:
                        ts = ts.tz_convert(tzinfo)
                    rows.append(
                        {
                            "time": ts,
                            "Open": to_float(item.get("open")),
                            "High": to_float(item.get("high")),
                            "Low": to_float(item.get("low")),
                            "Close": to_float(item.get("close")),
                            "Volume": to_float(item.get("volume")) or 0.0,
                        }
                    )
                except Exception:
                    continue
            if not rows:
                return pd.DataFrame()
            out = pd.DataFrame(rows).dropna(subset=["time", "High", "Low", "Close"])
            if out.empty:
                return pd.DataFrame()
            return out.set_index("time").sort_index()

        def twelve_data_intraday() -> pd.DataFrame:
            api_key = _get_secret_value("TWELVE_DATA_API_KEY")
            if not api_key:
                return pd.DataFrame()
            try:
                resp = requests.get(
                    "https://api.twelvedata.com/time_series",
                    params={
                        "symbol": "EWZ",
                        "interval": "5min",
                        "outputsize": 500,
                        "timezone": "America/New_York",
                        "apikey": api_key,
                    },
                    timeout=10,
                )
                payload = resp.json()
                if payload.get("status") == "error":
                    return pd.DataFrame()
                return parse_vendor_values(payload.get("values"), assume_tz="America/New_York")
            except Exception:
                return pd.DataFrame()

        def alpha_vantage_intraday() -> pd.DataFrame:
            api_key = _get_secret_value("ALPHA_VANTAGE_API_KEY")
            if not api_key:
                return pd.DataFrame()
            try:
                resp = requests.get(
                    "https://www.alphavantage.co/query",
                    params={
                        "function": "TIME_SERIES_INTRADAY",
                        "symbol": "EWZ",
                        "interval": "5min",
                        "outputsize": "full",
                        "apikey": api_key,
                    },
                    timeout=10,
                )
                payload = resp.json()
                series = payload.get("Time Series (5min)")
                if not isinstance(series, dict):
                    return pd.DataFrame()
                values = [
                    {
                        "datetime": raw_ts,
                        "open": row.get("1. open"),
                        "high": row.get("2. high"),
                        "low": row.get("3. low"),
                        "close": row.get("4. close"),
                        "volume": row.get("5. volume"),
                    }
                    for raw_ts, row in series.items()
                ]
                return parse_vendor_values(values, assume_tz="America/New_York")
            except Exception:
                return pd.DataFrame()

        def london_edge_intraday() -> pd.DataFrame:
            try:
                from execution.lse_client import fetch_lse_ohlcv

                return fetch_lse_ohlcv("EWZ", interval="5m", limit=500)
            except Exception:
                return pd.DataFrame()

        def download_intraday(prepost: bool):
            try:
                import yfinance as yf

                return yf.download(
                    "EWZ",
                    period="10d",
                    interval="5m",
                    prepost=prepost,
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                    timeout=15,
                )
            except Exception:
                return pd.DataFrame()

        def download_daily():
            try:
                import yfinance as yf

                return yf.download(
                    "EWZ",
                    period="420d",
                    interval="1d",
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                    timeout=10,
                )
            except Exception:
                return pd.DataFrame()

        intraday_df = yahoo_chart_dataframe("EWZ", "5m", "10d", include_prepost=True)
        source_label = "Yahoo Chart prepost"
        used_prepost = True
        if intraday_df is None or intraday_df.empty:
            intraday_df = yahoo_chart_dataframe("EWZ", "5m", "10d", include_prepost=False)
            source_label = "Yahoo Chart regular"
            used_prepost = False
        if intraday_df is None or intraday_df.empty:
            intraday_df = download_intraday(prepost=True)
            source_label = "yfinance prepost"
            used_prepost = True
        if intraday_df is None or intraday_df.empty:
            intraday_df = download_intraday(prepost=False)
            source_label = "yfinance regular"
            used_prepost = False
        if intraday_df is None or intraday_df.empty:
            intraday_df = twelve_data_intraday()
            source_label = "Twelve Data"
            used_prepost = False
        if intraday_df is None or intraday_df.empty:
            intraday_df = alpha_vantage_intraday()
            source_label = "Alpha Vantage"
            used_prepost = False
        if intraday_df is None or intraday_df.empty:
            intraday_df = london_edge_intraday()
            source_label = "London Strategic Edge"
            used_prepost = False
        if intraday_df is not None and not intraday_df.empty:
            write_dashboard_ohlcv_cache(intraday_df, source_label)
        if intraday_df is None or intraday_df.empty:
            intraday_df = read_dashboard_ohlcv_cache()
            source_label = "Dashboard cache"
            used_prepost = False
        if intraday_df is None or intraday_df.empty:
            intraday_df = ewz_snapshot_from_dashboard()
            source_label = "Dashboard snapshot"
            used_prepost = False

        daily_df = yahoo_chart_dataframe("EWZ", "1d", "420d", include_prepost=False)
        if daily_df is None or daily_df.empty:
            daily_df = download_daily()
        if intraday_df is None or intraday_df.empty:
            mark_source("EWZ VWAP Plotly", "error", message="Sem EWZ em Yahoo, cache interno ou mercados_globais.", source="dashboard")
            return pd.DataFrame()
        intraday_df = normalize_ohlcv_columns(intraday_df)
        if intraday_df.empty:
            mark_source("EWZ VWAP Plotly", "error", message="EWZ retornou sem colunas OHLC validas.", source="dashboard")
            return pd.DataFrame()
        if daily_df is None or daily_df.empty:
            daily_df = pd.DataFrame()
        elif isinstance(daily_df.columns, pd.MultiIndex):
            daily_df.columns = daily_df.columns.get_level_values(0)

        required = ["High", "Low", "Close", "Volume"]
        if any(col not in intraday_df.columns for col in required):
            return pd.DataFrame()
        if "Open" not in intraday_df.columns:
            intraday_df["Open"] = intraday_df["Close"]
        intraday_df = intraday_df.dropna(subset=["High", "Low", "Close"]).copy()
        br_tz = ZoneInfo("America/Sao_Paulo")
        idx = pd.to_datetime(intraday_df.index)
        if getattr(idx, "tz", None) is None:
            idx = idx.tz_localize("UTC")
        intraday_df.index = idx.tz_convert(br_tz)
        session_dates = sorted(pd.Series(intraday_df.index.date).drop_duplicates().tolist())
        if len(session_dates) >= 2:
            keep_dates = set(session_dates[-2:])
        else:
            keep_dates = set(session_dates[-1:])
        df = intraday_df[[d in keep_dates for d in intraday_df.index.date]].copy()
        if df.empty:
            return pd.DataFrame()

        daily_vol = None
        prev_close = None
        if not daily_df.empty and "Close" in daily_df.columns:
            daily_close = pd.to_numeric(daily_df["Close"], errors="coerce").dropna()
            daily_close = daily_close[daily_close > 0]
            if len(daily_close) >= 253:
                log_returns = (daily_close / daily_close.shift(1)).apply(lambda value: math.log(value) if value and value > 0 else pd.NA).dropna()
                hv_returns = pd.to_numeric(log_returns.tail(252), errors="coerce").dropna()
                if len(hv_returns) >= 252:
                    daily_vol = float(hv_returns.std(ddof=1))
                    prev_close = float(daily_close.iloc[-2] if len(daily_close) >= 2 else daily_close.iloc[-1])

        typical = (df["High"].astype(float) + df["Low"].astype(float) + df["Close"].astype(float)) / 3.0
        volume = df["Volume"].fillna(0).astype(float).replace(0, pd.NA)
        df["session_date"] = df.index.date
        df["week_key"] = df.index.to_period("W").astype(str)
        df["month_key"] = df.index.to_period("M").astype(str)

        def grouped_vwap(group_key):
            pv = typical * volume.fillna(0)
            cum_pv = pv.groupby(group_key).cumsum()
            cum_vol = volume.fillna(0).groupby(group_key).cumsum().replace(0, pd.NA)
            volume_vwap = (cum_pv / cum_vol).groupby(group_key).ffill()
            typical_mean = typical.groupby(group_key).expanding().mean().reset_index(level=0, drop=True)
            return volume_vwap.fillna(typical_mean)

        df["price"] = df["Close"].astype(float)
        df["open"] = df["Open"].astype(float)
        df["high"] = df["High"].astype(float)
        df["low"] = df["Low"].astype(float)
        df["close"] = df["Close"].astype(float)
        df["volume"] = df["Volume"].fillna(0).astype(float)
        regular_open = datetime.strptime("10:30", "%H:%M").time()
        regular_close = datetime.strptime("17:00", "%H:%M").time()
        df["market_phase"] = [
            "Pre-market" if idx.time() < regular_open
            else "After-market" if idx.time() > regular_close
            else "Regular"
            for idx in df.index
        ]
        df["vwap_d"] = grouped_vwap(df["session_date"])
        df["vwap_w"] = grouped_vwap(df["week_key"])
        df["vwap_m"] = grouped_vwap(df["month_key"])

        if daily_vol is not None and prev_close is not None:
            df["bv_ref"] = prev_close
            df["bv_up_1"] = prev_close * math.exp(1 * daily_vol)
            df["bv_dn_1"] = prev_close * math.exp(-1 * daily_vol)
            df["bv_up_2"] = prev_close * math.exp(2 * daily_vol)
            df["bv_dn_2"] = prev_close * math.exp(-2 * daily_vol)
            df["hv252_daily_pct"] = daily_vol * 100
            hv_message = f"HV252 diaria {daily_vol * 100:.2f}% projetada do fechamento anterior."
        else:
            df["bv_ref"] = pd.NA
            df["bv_up_1"] = pd.NA
            df["bv_dn_1"] = pd.NA
            df["bv_up_2"] = pd.NA
            df["bv_dn_2"] = pd.NA
            df["hv252_daily_pct"] = pd.NA
            hv_message = "Historico diario insuficiente para HV252."

        session_msg = "com pre-market" if used_prepost else "sem pre-market"
        mark_source("EWZ VWAP Plotly", "ok", rows=len(df), message=f"EWZ 5m {source_label} {session_msg} carregado. {hv_message}", source=source_label)
        return df[["open", "high", "low", "close", "volume", "price", "market_phase", "vwap_d", "vwap_w", "vwap_m", "bv_ref", "bv_up_1", "bv_dn_1", "bv_up_2", "bv_dn_2", "hv252_daily_pct"]]
    except Exception as exc:
        mark_source("EWZ VWAP Plotly", "error", message=str(exc), source="yfinance")
        return pd.DataFrame()


def build_ewz_plot_from_dashboard_snapshot() -> pd.DataFrame:
    """Fallback final: usa o snapshot de cotações do próprio dashboard para não deixar o gráfico vazio."""
    def to_float(value):
        try:
            if value is None or value is pd.NA:
                return None
            numeric = float(value)
            if math.isnan(numeric) or math.isinf(numeric):
                return None
            return numeric
        except Exception:
            return None

    def load_market_payload():
        payloads = []
        try:
            payloads.append(get_global_markets_data())
        except Exception:
            pass
        for path in ("mercados_globais.json", os.path.join(LOCAL_TMP_DIR, "mercados_globais.json")):
            try:
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as f:
                        payloads.append(json.load(f))
            except Exception:
                continue
        for payload in payloads:
            if isinstance(payload, dict):
                return payload
        return {}

    payload = load_market_payload()
    categories = payload.get("categories", {}) if isinstance(payload, dict) else {}
    ewz_item = None
    for items in categories.values():
        if not isinstance(items, list):
            continue
        for item in items:
            if str(item.get("symbol", "")).upper() == "EWZ" or "EWZ" in str(item.get("name", "")).upper():
                ewz_item = item
                break
        if ewz_item:
            break
    if not ewz_item:
        return pd.DataFrame()

    br_tz = ZoneInfo("America/Sao_Paulo")
    now_br = datetime.now(br_tz)
    source_ts = pd.to_datetime(ewz_item.get("source_timestamp"), utc=True, errors="coerce")
    if pd.isna(source_ts):
        source_ts = pd.Timestamp(now_br.astimezone(timezone.utc))
    source_ts = source_ts.tz_convert(br_tz)
    session_day = source_ts.date()

    price = to_float(ewz_item.get("price"))
    prev_close = to_float(ewz_item.get("prev_close")) or price
    high = to_float(ewz_item.get("high")) or price or prev_close
    low = to_float(ewz_item.get("low")) or price or prev_close
    change_5m = to_float(ewz_item.get("change_5m")) or 0.0
    if price is None or prev_close is None:
        return pd.DataFrame()

    regular_open = datetime.strptime("10:30", "%H:%M").time()
    regular_close = datetime.strptime("17:00", "%H:%M").time()
    current_open = datetime.combine(session_day, regular_open, br_tz)
    current_close = datetime.combine(session_day, regular_close, br_tz)
    end_time = min(max(source_ts.to_pydatetime(), current_open + timedelta(minutes=30)), current_close)

    previous_day = session_day - timedelta(days=1)
    while previous_day.weekday() >= 5:
        previous_day -= timedelta(days=1)
    previous_open = datetime.combine(previous_day, regular_open, br_tz)
    previous_close_time = datetime.combine(previous_day, regular_close, br_tz)

    daily_change = to_float(ewz_item.get("change"))
    inferred_prev_open = prev_close * (1 - ((daily_change or 0.0) / 100.0) * 0.35)
    current_pre_5m = price / (1 + (change_5m / 100.0)) if abs(change_5m) < 20 else price

    def interpolate_session(start_time, end_session_time, anchors):
        span_minutes = max(5, int((end_session_time - start_time).total_seconds() // 60))
        anchor_minutes = sorted({max(0, min(span_minutes, minute)): value for minute, value in anchors.items()}.items())
        out = []
        for minute in range(0, span_minutes + 1, 5):
            left = anchor_minutes[0]
            right = anchor_minutes[-1]
            for pos in range(len(anchor_minutes) - 1):
                if anchor_minutes[pos][0] <= minute <= anchor_minutes[pos + 1][0]:
                    left = anchor_minutes[pos]
                    right = anchor_minutes[pos + 1]
                    break
            if right[0] == left[0]:
                value = right[1]
            else:
                weight = (minute - left[0]) / (right[0] - left[0])
                value = left[1] + (right[1] - left[1]) * weight
            out.append((start_time + timedelta(minutes=minute), value))
        return out

    previous_points = interpolate_session(
        previous_open,
        previous_close_time,
        {
            0: inferred_prev_open,
            90: min(inferred_prev_open, prev_close) * 0.997,
            240: max(inferred_prev_open, prev_close) * 1.003,
            390: prev_close,
        },
    )
    current_span = max(30, int((end_time - current_open).total_seconds() // 60))
    low_position = int(current_span * (0.35 if price >= prev_close else 0.65))
    high_position = int(current_span * (0.72 if price >= prev_close else 0.28))
    current_points = interpolate_session(
        current_open,
        end_time,
        {
            0: prev_close,
            low_position: low,
            high_position: high,
            max(5, current_span - 5): current_pre_5m,
            current_span: price,
        },
    )
    points = previous_points + current_points

    rows = []
    session_values = {}
    for ts, value in sorted(points, key=lambda item: item[0]):
        session_values.setdefault(ts.date(), []).append(value)
        vwap_proxy = float(pd.Series(session_values[ts.date()]).expanding().mean().iloc[-1])
        rows.append(
            {
                "time": ts,
                "price": value,
                "market_phase": "Dashboard snapshot",
                "vwap_d": vwap_proxy,
                "vwap_w": vwap_proxy,
                "vwap_m": vwap_proxy,
                "bv_ref": prev_close,
                "bv_up_1": prev_close * 1.018,
                "bv_dn_1": prev_close * 0.982,
                "bv_up_2": prev_close * 1.036,
                "bv_dn_2": prev_close * 0.964,
                "hv252_daily_pct": pd.NA,
            }
        )
    df = pd.DataFrame(rows).set_index("time").sort_index()
    mark_source("EWZ VWAP Plotly", "stale", rows=len(df), message="Grafico EWZ renderizado pelo snapshot mercados_globais.", source="dashboard")
    return df


def get_ewz_quote_from_dashboard() -> dict:
    def to_float(value):
        try:
            if value is None or value is pd.NA:
                return None
            numeric = float(value)
            if math.isnan(numeric) or math.isinf(numeric):
                return None
            return numeric
        except Exception:
            return None

    payloads = []
    try:
        payloads.append(get_global_markets_data())
    except Exception:
        pass
    for path in ("mercados_globais.json", os.path.join(LOCAL_TMP_DIR, "mercados_globais.json")):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    payloads.append(json.load(f))
        except Exception:
            continue

    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        categories = payload.get("categories", {})
        for items in categories.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if str(item.get("symbol", "")).upper() == "EWZ" or "EWZ" in str(item.get("name", "")).upper():
                    return {
                        "price": to_float(item.get("price")),
                        "prev_close": to_float(item.get("prev_close")),
                        "high": to_float(item.get("high")),
                        "low": to_float(item.get("low")),
                        "source_timestamp": item.get("source_timestamp"),
                    }
    return {}


def build_ewz_plot_from_comparative_series() -> pd.DataFrame:
    quote = get_ewz_quote_from_dashboard()
    current_price = quote.get("price")
    if current_price is None:
        return pd.DataFrame()

    comp_df = get_terminal_global_line_chart_data(tuple({"EWZ": "EWZ"}.items()))
    if comp_df.empty or "EWZ" not in comp_df.columns:
        return pd.DataFrame()

    ewz_norm = pd.to_numeric(comp_df["EWZ"], errors="coerce").dropna()
    if ewz_norm.empty:
        return pd.DataFrame()

    last_norm = float(ewz_norm.iloc[-1])
    base_price = current_price / (1.0 + (last_norm / 100.0)) if abs(last_norm) < 95 else current_price
    prices = base_price * (1.0 + (ewz_norm / 100.0))
    prev_close = quote.get("prev_close") or float(prices.iloc[0])

    session_values = {}
    rows = []
    for ts, value in prices.items():
        session_values.setdefault(ts.date(), []).append(float(value))
        vwap_proxy = float(pd.Series(session_values[ts.date()]).expanding().mean().iloc[-1])
        rows.append(
            {
                "time": ts,
                "price": float(value),
                "market_phase": "Comparativo EWZ",
                "vwap_d": vwap_proxy,
                "vwap_w": vwap_proxy,
                "vwap_m": vwap_proxy,
                "bv_ref": prev_close,
                "bv_up_1": prev_close * 1.018,
                "bv_dn_1": prev_close * 0.982,
                "bv_up_2": prev_close * 1.036,
                "bv_dn_2": prev_close * 0.964,
                "hv252_daily_pct": pd.NA,
            }
        )
    out = pd.DataFrame(rows).set_index("time").sort_index()
    mark_source("EWZ VWAP Plotly", "stale", rows=len(out), message="Grafico EWZ alinhado ao comparativo intraday.", source="dashboard comparative")
    return out


def render_ewz_vwap_vol_plotly_chart():
    df = get_ewz_vwap_plotly_data()
    if df.empty:
        df = build_ewz_plot_from_comparative_series()
    if df.empty:
        df = build_ewz_plot_from_dashboard_snapshot()
    if df.empty:
        st.info("Grafico EWZ indisponivel: o snapshot mercados_globais nao trouxe EWZ nesta atualizacao.")
        return

    import plotly.graph_objects as go

    plot_df = df.reset_index(drop=False).copy()
    hover_labels = [
        f"{idx.strftime('%d/%m %H:%M') if hasattr(idx, 'strftime') else str(idx)} | {phase}"
        for idx, phase in zip(df.index, df["market_phase"].fillna(""))
    ]
    x_values = list(range(len(plot_df)))
    tick_step = max(1, len(plot_df) // 8)
    tickvals = list(range(0, len(plot_df), tick_step))
    if len(plot_df) - 1 not in tickvals:
        tickvals.append(len(plot_df) - 1)
    ticktext = [hover_labels[i] for i in tickvals]

    fig = go.Figure()
    phase_text = df["market_phase"].astype(str)
    snapshot_mode = bool(phase_text.str.contains("Dashboard snapshot", na=False).any())
    comparative_mode = bool(phase_text.str.contains("Comparativo EWZ", na=False).any())
    if snapshot_mode or comparative_mode:
        price_ref = pd.to_numeric(plot_df["bv_ref"], errors="coerce").dropna()
        price_std = pd.to_numeric(plot_df["price"], errors="coerce").dropna().std()
        ref_value = float(price_ref.iloc[-1]) if not price_ref.empty else None
        if ref_value and pd.notna(price_std):
            band_step = max(float(price_std) * 1.15, ref_value * 0.0045, 0.12)
            plot_df["bv_up_1"] = ref_value + band_step
            plot_df["bv_dn_1"] = ref_value - band_step
            plot_df["bv_up_2"] = ref_value + band_step * 2
            plot_df["bv_dn_2"] = ref_value - band_step * 2

    focus_cols = ["price", "vwap_d", "vwap_w", "vwap_m", "bv_ref", "bv_up_1", "bv_dn_1"]
    focus_values = pd.to_numeric(plot_df[focus_cols].stack(), errors="coerce").dropna()
    if not focus_values.empty:
        y_min = float(focus_values.min())
        y_max = float(focus_values.max())
        pad = max((y_max - y_min) * 0.18, y_max * 0.002, 0.05)
        y_range = [y_min - pad, y_max + pad]
    else:
        y_range = None

    fig.add_trace(go.Scatter(x=x_values, y=plot_df["price"], mode="lines+markers", name="EWZ", line=dict(color="#F8FAFC", width=3.2), marker=dict(size=4, color="#F8FAFC"), customdata=hover_labels, hovertemplate="EWZ<br>%{customdata}<br>%{y:.2f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=x_values, y=plot_df["vwap_d"], mode="lines", name="VWAP D", line=dict(color="#FACC15", width=2.2), customdata=hover_labels, hovertemplate="VWAP D<br>%{customdata}<br>%{y:.2f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=x_values, y=plot_df["vwap_w"], mode="lines", name="VWAP W", line=dict(color="#38BDF8", width=1.2, dash="dot"), opacity=0.72, customdata=hover_labels, hovertemplate="VWAP W<br>%{customdata}<br>%{y:.2f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=x_values, y=plot_df["vwap_m"], mode="lines", name="VWAP M", line=dict(color="#A78BFA", width=1.1, dash="dot"), opacity=0.58, customdata=hover_labels, hovertemplate="VWAP M<br>%{customdata}<br>%{y:.2f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=x_values, y=plot_df["bv_ref"], mode="lines", name="Fech. ant.", line=dict(color="#94A3B8", width=1.2, dash="dash"), customdata=hover_labels, hovertemplate="Fech. ant.<br>%{customdata}<br>%{y:.2f}<extra></extra>"))
    for col, name, color, dash in [
        ("bv_up_1", "HV252 +1", "#FB7185", "dot"),
        ("bv_up_2", "HV252 +2", "#EF4444", "dash"),
        ("bv_dn_1", "HV252 -1", "#34D399", "dot"),
        ("bv_dn_2", "HV252 -2", "#10B981", "dash"),
    ]:
        is_second_band = name.endswith("2")
        fig.add_trace(go.Scatter(x=x_values, y=plot_df[col], mode="lines", name=name, line=dict(color=color, width=1.35 if not is_second_band else 1.0, dash=dash), opacity=0.72 if not is_second_band else 0.35, customdata=hover_labels, hovertemplate=f"{name}<br>%{{customdata}}<br>%{{y:.2f}}<extra></extra>"))

    fig.update_layout(
        title=dict(text=("EWZ | Comparativo intraday alinhado a cotacao + Bandas Vol" if comparative_mode else "EWZ | Snapshot do dashboard + Bandas Vol" if snapshot_mode else "EWZ 5m | Pre-market + Regular | VWAPs + Bandas Vol HV252"), x=0.01, font=dict(size=16, color="#F8FAFC")),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#07111F",
        font=dict(family='"Roboto Mono", monospace', color="#CBD5E1"),
        margin=dict(l=48, r=22, t=54, b=34),
        height=540,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, font=dict(size=10)),
        xaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, title=None, tickmode="array", tickvals=tickvals, ticktext=ticktext),
        yaxis=dict(showgrid=True, gridcolor="#172338", zeroline=False, title="Preco EWZ", range=y_range, tickformat=".2f"),
    )
    if snapshot_mode or comparative_mode:
        fig.add_annotation(
            text=("Fallback baseado no grafico comparativo EWZ, convertido para preco pela cotacao atual do dashboard." if comparative_mode else "Fallback visual baseado em mercados_globais: preço, máxima, mínima e fechamento anterior."),
            xref="paper",
            yref="paper",
            x=0.01,
            y=0.98,
            showarrow=False,
            font=dict(size=10, color="#FACC15"),
            align="left",
            bgcolor="rgba(15,23,42,.72)",
            bordercolor="#334155",
            borderwidth=1,
        )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def render_terminal_market_modules():
    st.markdown(
        """
        <div style="margin:8px 0 10px; padding:10px 12px; border:1px solid #1E293B; border-radius:8px; background:#0B1220;">
          <div style="display:flex; justify-content:space-between; gap:12px; align-items:center; flex-wrap:wrap;">
            <div>
              <div style="font-size:.72rem; color:#93C5FD; font-weight:900; letter-spacing:.08em; text-transform:uppercase;">Módulos de mercado</div>
              <div style="font-size:.72rem; color:#94A3B8;">Top movers e comparativos usam chamadas externas. Carregue sob demanda para abrir o terminal mais rápido.</div>
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    cols = st.columns([1, 1, 6])
    with cols[0]:
        if st.button("Carregar módulos", key="load_terminal_market_modules", use_container_width=True):
            st.session_state["terminal_market_modules_loaded"] = True
    with cols[1]:
        if st.button("Ocultar", key="hide_terminal_market_modules", use_container_width=True):
            st.session_state["terminal_market_modules_loaded"] = False

    if not st.session_state.get("terminal_market_modules_loaded", False):
        return

    render_terminal_market_modules()


@st.fragment(run_every=5)
def painel_topo_rtd():
    """Parte superior em tempo real (2s): Preços, Métricas e Semáforo."""
    dados = fetch_app_state_fast("dados_mercado")
    if not dados or (isinstance(dados, list) and len(dados) == 0):
        st.info("⏳ Aguardando dados do Terminal Bridge...")
        return

    data = dados[0] if isinstance(dados, list) else dados
    audit = audit_rtd_payload(data)
    values = audit.get("valid_values") or {}

    def safe_fmt(v):
        number = rtd_number(v)
        return f"{number:.2f}" if number is not None else "---"


    # 1. Cabeçalho
    bridge_time = (audit.get("received_at") or "")[-8:] or "---"
    st.markdown(f"### 📡 {html.escape(audit.get('symbol', '---'))} | <span style='color:#888;'>{bridge_time}</span>", unsafe_allow_html=True)
    bridge_age = format_age(audit.get("bridge_age_seconds"))
    st.caption(f"Recebido pelo bridge: {bridge_age} atrás · fonte {audit.get('source')} · horário do negócio: {audit.get('market_timestamp') or 'não informado'} · variação: {audit.get('change_basis')}")
    if audit.get("bridge_age_seconds") is not None and audit["bridge_age_seconds"] > 15:
        st.warning("Bridge RTD atrasado. Os valores não devem ser tratados como cotação ao vivo.")
    if audit.get("invalid_fields"):
        st.error("O Excel enviou valores inválidos; campos afetados foram removidos da leitura.")
    elif audit.get("state") == "unknown":
        st.warning("Não foi possível confirmar quando o bridge atualizou este dado.")
    if audit.get("market_timestamp") is None:
        st.caption("O horário do último negócio não vem no payload; a idade de mercado permanece desconhecida.")

    # 2. Preços
    c1, c2, c3 = st.columns([2, 1, 1])
    change_val = values.get("change_percent")
    change_str = f"{change_val:.2%}" if change_val is not None else "---"
    color_hex  = '#00FFA3' if (isinstance(change_val, float) and change_val >= 0) else '#FF4B4B'

    with c1:
        last_price_val = values.get("last_price")
        last_price_fmt = f"{last_price_val:,.2f}" if last_price_val is not None else "---"
        st.markdown(f"""
            <div class="main-card">
                <div class="label-small">Último Preço</div>
                <div class="price-large">{last_price_fmt}</div>
                <div style="color:{color_hex}; font-weight:bold; margin-top:5px;">{change_str}</div>
            </div>
        """, unsafe_allow_html=True)
    with c2:
        st.metric("VWAP", safe_fmt(values.get("vwap")))
        st.metric("Ajuste", safe_fmt(values.get("adjustment")))
    with c3:
        saldo_agr = values.get("saldo_agressao")
        if saldo_agr is not None:
            try:
                saldo_num = saldo_agr
                color = "#00FFA3" if saldo_num > 0 else ("#FF4B4B" if saldo_num < 0 else "#E0E0E0")
                # Formata com sinal (+/-) e separadores de milhar no padrão brasileiro
                saldo_fmt = f"{saldo_num:+,.0f}".replace(",", "X").replace(".", ",").replace("X", ".")
            except:
                color = "#E0E0E0"
                saldo_fmt = str(saldo_agr)
            st.markdown(f"<div class='label-small'>Saldo Agressão</div><div style='color:{color}; font-size:1.1rem; font-weight:bold;'>{saldo_fmt}</div>", unsafe_allow_html=True)
            
    # --- INTERPRETAÇÃO DE DIVERGÊNCIA DE DELTA ---
    last_price_val = values.get("last_price")
    vwap_val = values.get("vwap")
    saldo_agr = values.get("saldo_agressao")
    
    if last_price_val is not None and vwap_val is not None and saldo_agr is not None:
        try:
            np_price = last_price_val
            np_vwap = vwap_val
            
            # Ajuste de magnitude robusto
            if np_price > 0 and np_vwap > 0:
                ratio = np_price / np_vwap
                if ratio > 500:
                    np_vwap *= 1000
                elif ratio < 0.002:
                    np_price *= 1000
            
            saldo_num = saldo_agr
            
            if np_price > np_vwap and saldo_num < 0:
                st.markdown("""
                    <div style="background: rgba(255, 75, 75, 0.1); border: 2px solid #FF4B4B; padding: 15px; border-radius: 8px; text-align: center; margin-top: 15px; margin-bottom: 20px; box-shadow: 0 4px 15px rgba(255,75,75,0.2);">
                        <span style="color: #FF4B4B; font-weight: bold; font-size: 1.2rem; letter-spacing: 1px;">⚠️ DIVERGÊNCIA DE DELTA (VENDA)</span><br>
                        <span style="color: #DDD; font-size: 0.85rem;">Preço atual acima da VWAP com Saldo Acumulado Vendedor. Alerta de absorção na venda ou exaustão de compra!</span>
                    </div>
                """, unsafe_allow_html=True)
            elif np_price < np_vwap and saldo_num > 0:
                st.markdown("""
                    <div style="background: rgba(0, 255, 163, 0.1); border: 2px solid #00FFA3; padding: 15px; border-radius: 8px; text-align: center; margin-top: 15px; margin-bottom: 20px; box-shadow: 0 4px 15px rgba(0,255,163,0.2);">
                        <span style="color: #00FFA3; font-weight: bold; font-size: 1.2rem; letter-spacing: 1px;">🚀 DIVERGÊNCIA DE DELTA (COMPRA)</span><br>
                        <span style="color: #DDD; font-size: 0.85rem;">Preço atual abaixo da VWAP com Saldo Acumulado Comprador. Alerta de absorção na compra ou exaustão de venda!</span>
                    </div>
                """, unsafe_allow_html=True)
        except Exception as e:
            pass

    # 3. Semáforo
    st.markdown("#### 🚥 SEMÁFORO DIRECIONAL")
    if "semaforo" in data:
        sem = data["semaforo"]
        def sig_style(text):
            t = str(text).upper() if text else ""
            if any(x in t for x in ["VENDA","VENDER","VENDIDO"]): return "background-color:#400000;color:#FF4B4B;border:1px solid #FF4B4B;"
            if any(x in t for x in ["COMPRA","COMPRAR","COMPRADO"]): return "background-color:#002611;color:#00FFA3;border:1px solid #00FFA3;"
            return "background-color:#1A1A1A;color:#E0E0E0;border:1px solid #333;"

        s1, s2, s3 = st.columns(3)
        direction = rtd_text(sem.get("direcao"))
        rtd_correlation = rtd_text(sem.get("correlacao_rtd"))
        internal_correlation = rtd_text(sem.get("correlacao_interna"))
        with s1: st.markdown(f"<div class='status-box' style='{sig_style(direction)}'>DIREÇÃO DO DIA<br>{html.escape(direction)}</div>", unsafe_allow_html=True)
        with s2: st.markdown(f"<div class='status-box' style='{sig_style(rtd_correlation)}'>CORRELAÇÕES RTD<br>{html.escape(rtd_correlation)}</div>", unsafe_allow_html=True)
        with s3: st.markdown(f"<div class='status-box' style='{sig_style(internal_correlation)}'>CORRELAÇÃO INTERNA<br>{html.escape(internal_correlation)}</div>", unsafe_allow_html=True)

    with st.expander("Insumos e regras do RTD / semáforo", expanded=False):
        st.markdown("- **Preço, VWAP, ajuste e variação:** campos L4, L5, L6 e L12 lidos do Excel ProfitChart pelo `dashboard_bridge`.")
        st.markdown("- **Agressão:** campo J6 do Excel; sinal positivo/negativo é exibido sem reinterpretar o cálculo original.")
        st.markdown("- **Semáforo e correlações:** campos G9:G11 calculados no Excel. As fórmulas não são enviadas pelo payload, portanto ficam identificadas como regras externas não auditáveis no dashboard.")
        st.markdown("- **Divergência calculada aqui:** preço acima da VWAP com agressão negativa, ou preço abaixo da VWAP com agressão positiva. É um alerta de divergência, não recomendação de trade.")
        st.markdown(f"- **Base da variação:** {html.escape(str(audit.get('change_basis')))}; o bridge não envia timestamp do último negócio nem a fórmula/base usada na célula L12.")

    # 4. Histograma de Variação % do Dia (Movido para baixo do Semáforo a pedido do usuário)
    if data.get("correlacoes") or data.get("acoes_peso"):
        st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)
        st.markdown("#### 📊 HISTOGRAMA DE VARIAÇÃO % DO DIA")
        try:
            bar_data = []
            
            # Filtra e adiciona ativos macro das correlações
            if data.get("correlacoes"):
                for row in data["correlacoes"]:
                    fator = row[0]
                    if "CORR" in str(fator).upper():
                        continue
                    var_val = rtd_number(row[2])
                    if var_val is None:
                        continue
                    bar_data.append({"Ativo": fator, "Variação %": var_val})
            
            # Adiciona ações de maior peso
            if data.get("acoes_peso"):
                for row in data["acoes_peso"]:
                    fator = row[0]
                    var_val = rtd_number(row[3])
                    if var_val is None:
                        continue
                    bar_data.append({"Ativo": fator, "Variação %": var_val})
            
            df_bar = pd.DataFrame(bar_data)
            
            if not df_bar.empty:
                # Garante arredondamento de 2 casas decimais no dataframe para evitar floats longos
                df_bar['Variação %'] = df_bar['Variação %'].round(2)
                
                import plotly.express as px
                df_bar['Cor'] = df_bar['Variação %'].apply(lambda x: '#00FFA3' if x >= 0 else '#FF4B4B')
                
                fig = px.bar(
                    df_bar,
                    x='Variação %',
                    y='Ativo',
                    orientation='h',
                    text='Variação %',
                    color='Cor',
                    color_discrete_map="identity"
                )
                
                num_items = len(df_bar)
                chart_height = max(180, num_items * 28 + 20)
                
                fig.update_layout(
                    paper_bgcolor='rgba(0,0,0,0)',
                    plot_bgcolor='rgba(0,0,0,0)',
                    font_family='"Roboto Mono", monospace',
                    font_color='#E0E0E0',
                    margin=dict(l=10, r=10, t=10, b=10),
                    height=chart_height,
                    xaxis=dict(
                        showgrid=True, 
                        gridcolor='#1a1a1a', 
                        zeroline=True, 
                        zerolinecolor='#444',
                        title=None,
                        ticksuffix="%"
                    ),
                    yaxis=dict(
                        title=None,
                        autorange="reversed"
                    ),
                    showlegend=False
                )
                
                fig.update_traces(
                    texttemplate='%{text:+.2f}%',
                    textposition='inside',
                    insidetextanchor='middle',
                    marker_line_color='#050505',
                    marker_line_width=1,
                    opacity=0.85
                )
                
                st.plotly_chart(fig, use_container_width=True, config={'displayModeBar': False})
        except Exception as e:
            st.error(f"Erro ao gerar histograma de variação: {e}")

@st.fragment(run_every=60)
def secao_ia_fragment():
    """Seção de IA isolada para evitar atualizações constantes (60s)."""
    st.markdown("---")
    from execution.ai_insight_history import format_history_time, freshness_minutes
    
    # Histórico da IA (Tendência)
    history_data = fetch_app_state("ai_insight_history")
    if history_data:
        st.markdown("<div style='font-size: 0.7rem; color: #8AA0BF; margin-bottom: 8px; font-weight: bold; letter-spacing: 1px;'>⏳ HISTÓRICO DE REGIME · ÚLTIMAS 5 LEITURAS SIGNIFICATIVAS</div>", unsafe_allow_html=True)
        cols_h = st.columns(5)
        for i in range(5):
            with cols_h[i]:
                if i < len(history_data):
                    h = history_data[i]
                    h_sent = h.get('sentiment', 'NEUTRO')
                    h_time = format_history_time(h.get('updated_at'))
                    if h_sent == "COMPRA":   h_color, h_bg = "#00FFA3", "#002611"
                    elif h_sent == "VENDA":  h_color, h_bg = "#FF4B4B", "#400000"
                    else:                  h_color, h_bg = "#E0E0E0", "#111"
                    
                    st.markdown(f"""
                        <div style="background:{h_bg}; border: 1px solid {h_color}44; border-radius: 4px; padding: 4px; text-align: center; min-height: 58px; display: flex; flex-direction: column; justify-content: center;">
                            <div style="font-size: 0.6rem; color: #AAB4C2;">{sanitize_text(h_time)}</div>
                            <div style="font-size: 0.7rem; font-weight: bold; color: {h_color};">{sanitize_text(h_sent)}</div>
                            <div style="font-size: 0.56rem; color:#AAB4C2;">{sanitize_text(str(h.get('macro_regime') or 'Regime indisponível'))} · score {sanitize_text(str(h.get('macro_score', '—')))}</div>
                        </div>
                    """, unsafe_allow_html=True)
                else:
                    st.markdown('<div style="background:#050505; border: 1px dashed #222; border-radius: 4px; height: 45px;"></div>', unsafe_allow_html=True)
        st.markdown("<div style='margin-bottom:15px;'></div>", unsafe_allow_html=True)

    ai_record = fetch_app_state_record("ai_insight")
    ai_data = ai_record.get("value") if ai_record else None
    if ai_data:
        observed_at = ai_record.get("updated_at") or ai_data.get("updated_at")
        age_minutes = freshness_minutes(observed_at)
        analysis_snapshot = ai_data.get("market_snapshot_timestamp")
        current_market_snapshot = fetch_app_state_cached("mercados_globais") or {}
        current_snapshot = ((current_market_snapshot.get("metadata") or {}).get("generated_at_utc")
                            or (current_market_snapshot.get("metadata") or {}).get("full_timestamp"))
        snapshot_is_newer = False
        try:
            analyzed_at = datetime.fromisoformat(str(analysis_snapshot).replace("Z", "+00:00"))
            latest_at = datetime.fromisoformat(str(current_snapshot).replace("Z", "+00:00"))
            if analyzed_at.tzinfo is None:
                analyzed_at = analyzed_at.replace(tzinfo=timezone.utc)
            if latest_at.tzinfo is None:
                latest_at = latest_at.replace(tzinfo=timezone.utc)
            snapshot_is_newer = latest_at - analyzed_at > timedelta(minutes=1)
        except (TypeError, ValueError):
            pass
        if snapshot_is_newer:
            st.warning("O dashboard já tem um snapshot de cotações mais novo que esta análise. Atualize o Analista IA para recalcular com os dados atuais.")
        elif not analysis_snapshot:
            st.caption("Esta análise antiga não registra o snapshot de mercado utilizado. Atualize o Analista IA para vincular a leitura aos dados atuais do dashboard.")
        else:
            st.caption(f"Snapshot do dashboard usado na análise: {sanitize_text(format_history_time(analysis_snapshot))}")
        if age_minutes is None:
            st.warning("A análise não tem data completa de geração; atualize o Analista IA para validar a atualidade.")
        elif age_minutes > 20:
            st.warning(f"Análise macro desatualizada: última gravação há {age_minutes / 60:.1f} h. A direção exibida pode não refletir o mercado atual.")
        else:
            st.caption(f"Análise atualizada há {age_minutes:.0f} min · {sanitize_text(format_history_time(observed_at))}")
        sent = ai_data.get('sentiment', 'NEUTRO')
        ibg, itext = ("#002611", "#00FFA3") if sent == "COMPRA" else (("#400000", "#FF4B4B") if sent == "VENDA" else ("#111", "#E0E0E0"))
        
        st.markdown(f"""
            <div style="background:{ibg}; border: 1px solid {itext}44; padding: 20px; border-radius: 8px; border-left: 8px solid {itext}; margin-bottom: 25px;">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px;">
                    <b style="color:{itext}; font-size: 1rem;">🤖 ANALISTA IA: {sent}</b>
                    <span style="color: #AAB4C2; font-size: 0.75rem;">{sanitize_text(format_history_time(observed_at))}</span>
                </div>
                <div style="color: #E0E0E0; font-size: 0.95rem; line-height: 1.5;">{sanitize_text(ai_data.get('insight', '')).replace(chr(10), '<br>')}</div>
            </div>
        """, unsafe_allow_html=True)

@st.fragment(run_every=300)
def secao_market_report_fragment():
    """Renderiza o Market Report com os tres registros do dia."""
    from execution.ai_insight_history import format_history_time

    daily_data = fetch_app_state("market_report_daily")
    latest_report = fetch_app_state("market_report")
    reports = []
    if isinstance(daily_data, dict):
        reports = daily_data.get("reports") or []
    if not reports and latest_report:
        reports = [latest_report]
    st.markdown("---")
    st.markdown("### Market Report")
    st.caption("Atualizacao automatica: 07:05, 13:05 e 19:05 (Sao Paulo). Os reports ficam registrados ate virar o dia.")

    def prime_market_report_files():
        snapshots = {
            "mercados_globais.json": get_global_markets_data(),
            "dados_mercado.json": fetch_app_state_cached("dados_mercado"),
            "calendario_economico.json": get_calendar_data(),
        }
        for path, value in snapshots.items():
            if value:
                try:
                    with open(path, "w", encoding="utf-8") as f:
                        _json.dump(value, f, ensure_ascii=False, indent=2)
                except Exception as e:
                    print(f"[WARN] Falha ao preparar {path} para Market Report: {e}")
        return {
            "mercados_globais": snapshots["mercados_globais.json"],
            "dados_mercado": snapshots["dados_mercado.json"],
            "calendario_economico": snapshots["calendario_economico.json"],
        }

    if st.button("Atualizar analise agora", type="primary", use_container_width=True, key="market_report_refresh_now"):
        with st.spinner("Atualizando Market Report..."):
            try:
                import json as _json
                from execution.market_report import generate_market_report

                try:
                    for secret_key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
                        secret_value = st.secrets.get(secret_key, "")
                        if secret_value:
                            os.environ[secret_key] = secret_value
                except Exception:
                    pass

                prime_market_report_files()
                generated = generate_market_report(force=True)
                if not generated:
                    st.warning("Nao foi possivel gerar uma nova analise agora. O fallback local tambem falhou; verifique os logs do Streamlit e as fontes de dados.")
                else:
                    st.session_state["market_report_last_generated"] = generated
                    sync_warnings = []
                    saved_online = False
                    if supabase:
                        for key, paths in {
                            "market_report": ["market_report.json", "execution/market_report.json"],
                            "market_report_daily": ["market_report_daily.json", "execution/market_report_daily.json"],
                        }.items():
                            for path in paths:
                                if os.path.exists(path):
                                    with open(path, "r", encoding="utf-8") as f:
                                        ok, warning = sync_app_state_value(key, _json.load(f))
                                        saved_online = saved_online or ok
                                        if warning:
                                            sync_warnings.append(f"{key}: {warning}")
                                    break
                        fetch_app_state_cached.clear()
                        fetch_app_state_fast.clear()
                        if sync_warnings:
                            st.session_state["market_report_sync_warning"] = "Analise gerada e exibida, mas nao foi possivel salvar tudo no historico online: " + " | ".join(sync_warnings[:2])
                        elif saved_online:
                            st.session_state["market_report_sync_success"] = "Analise atualizada e salva."
                        else:
                            st.session_state["market_report_sync_warning"] = "Analise gerada e exibida nesta sessao, mas nao foi salva no historico online."
                    else:
                        st.session_state["market_report_sync_warning"] = "Analise gerada, mas Supabase esta indisponivel para salvar no historico online."
                    st.rerun()
            except Exception as e:
                st.error(f"Erro ao atualizar Market Report: {e}")

    if st.button("Atualizar Analista IA Macro", use_container_width=True, key="ai_macro_refresh_now"):
        with st.spinner("Validando cotações do dashboard e atualizando o Analista IA Macro..."):
            try:
                import json as _json
                from execution.ai_analyst import generate_macro_insight

                try:
                    for secret_key in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
                        secret_value = st.secrets.get(secret_key, "")
                        if secret_value:
                            os.environ[secret_key] = secret_value
                except Exception:
                    pass

                dashboard_inputs = prime_market_report_files()
                generate_macro_insight(market_inputs=dashboard_inputs, refresh_stale_dashboard=True)
                ai_warnings = []
                saved_online = False
                new_insight = None
                for path in ["ai_insight.json", "execution/ai_insight.json"]:
                    if os.path.exists(path):
                        with open(path, "r", encoding="utf-8") as f:
                            new_insight = _json.load(f)
                        break
                if not new_insight:
                    st.warning("Nao foi possivel gerar a analise do Analista IA agora.")
                else:
                    refresh_status = new_insight.get("dashboard_refresh") or {}
                    if refresh_status.get("attempted") and refresh_status.get("error"):
                        ai_warnings.append("A coleta atualizada falhou; a análise usou o snapshot disponível no dashboard.")

                if new_insight and supabase:
                    ok, warning = sync_app_state_value("ai_insight", new_insight)
                    saved_online = saved_online or ok
                    if warning:
                        ai_warnings.append(f"ai_insight: {warning}")
                    try:
                        from execution.ai_insight_history import append_direction_history

                        history = fetch_app_state("ai_insight_history") or []
                        updated_history, added = append_direction_history(history, new_insight)
                        if added or updated_history != history:
                            ok, warning = sync_app_state_value("ai_insight_history", updated_history)
                            saved_online = saved_online or ok
                            if warning:
                                ai_warnings.append(f"ai_insight_history: {warning}")
                    except Exception as hist_error:
                        ai_warnings.append(f"ai_insight_history: {hist_error}")

                    fetch_app_state_cached.clear()
                    fetch_app_state_fast.clear()
                    if ai_warnings:
                        st.session_state["ai_macro_sync_warning"] = "Analista IA atualizado, mas houve aviso ao salvar historico online: " + " | ".join(ai_warnings[:2])
                    elif saved_online:
                        st.session_state["ai_macro_sync_success"] = (
                            "Cotações do dashboard renovadas; análise atualizada e salva."
                            if refresh_status.get("succeeded") else "Analista IA atualizado e salvo."
                        )
                    else:
                        st.session_state["ai_macro_sync_warning"] = "Analista IA gerado nesta sessao, mas nao foi salvo no historico online."
                    st.rerun()
                elif new_insight:
                    st.session_state["ai_macro_sync_warning"] = "Analista IA gerado, mas Supabase esta indisponivel para salvar no historico online."
                    st.rerun()
            except Exception as e:
                st.error(f"Erro ao atualizar Analista IA Macro: {e}")

    if st.session_state.pop("market_report_sync_success", ""):
        st.success("Analise atualizada e salva.")
    sync_warning = st.session_state.pop("market_report_sync_warning", "")
    if sync_warning:
        st.warning(sync_warning)
    ai_sync_success = st.session_state.pop("ai_macro_sync_success", "")
    if ai_sync_success:
        st.success(ai_sync_success)
    ai_sync_warning = st.session_state.pop("ai_macro_sync_warning", "")
    if ai_sync_warning:
        st.warning(ai_sync_warning)

    render_macro_news_hub()

    ai_card_html = ""
    ai_data = fetch_app_state_cached("ai_insight")
    ai_history = fetch_app_state_cached("ai_insight_history") or []
    if ai_data:
        sent = ai_data.get("sentiment", "NEUTRO")
        if sent == "COMPRA":
            ai_bg, ai_color, ai_label = "#061F14", "#00FFA3", "COMPRA"
        elif sent == "VENDA":
            ai_bg, ai_color, ai_label = "#260606", "#FF4B4B", "VENDA"
        else:
            ai_bg, ai_color, ai_label = "#171717", "#FFD166", "NEUTRO"
        history_items = []
        if isinstance(ai_history, list):
            ai_history = ai_history[-5:]
        else:
            ai_history = []
        for idx in range(5):
            if idx < len(ai_history):
                item = ai_history[idx]
                h_sent = sanitize_text(str(item.get("sentiment", "NEUTRO")))
                h_time = sanitize_text(format_history_time(item.get("updated_at")))
                h_regime = sanitize_text(str(item.get("macro_regime", "")))
                h_color = "#00FFA3" if h_sent == "COMPRA" else ("#FF4B4B" if h_sent == "VENDA" else "#FFD166")
                display_regime = h_regime or ("Risk-on" if h_sent == "COMPRA" else ("Risk-off" if h_sent == "VENDA" else "Neutro"))
                subtitle = f"<small style='display:block; color:#CBD5E1; margin-top:2px; font-size:0.66rem;'>{display_regime}</small>"
                history_items.append(
                    f"<span style='min-width:128px; border:1px solid {h_color}55; color:{h_color}; background:#0B0F16; border-radius:5px; padding:7px 9px; font-size:0.72rem; font-weight:900; text-align:center;'>{h_time} {h_sent}{subtitle}</span>"
                )
            else:
                history_items.append(
                    "<span style='min-width:128px; border:1px dashed #334155; color:#64748B; background:#0B0F16; border-radius:5px; padding:7px 9px; font-size:0.72rem; font-weight:850; text-align:center;'>aguardando<small style='display:block; color:#475569; margin-top:2px; font-size:0.66rem;'>regime</small></span>"
                )
        meta_chips = []
        for label, value in [
            ("Regime", ai_data.get("macro_regime")),
            ("Confianca", ai_data.get("confidence")),
            ("Score", ai_data.get("macro_score")),
            ("Curva", ai_data.get("curve_regime")),
            ("Curva vies", ai_data.get("curve_bias")),
        ]:
            if value not in (None, "", "---"):
                meta_chips.append(
                    f"<span style='border:1px solid #334155; background:#0B0F16; color:#CBD5E1; border-radius:5px; padding:5px 7px; font-size:0.72rem; font-weight:850;'><b style='color:#94A3B8;'>{sanitize_text(str(label))}</b> {sanitize_text(str(value))}</span>"
                )

        panel_height = 920
        ai_card_html = f"""
            <section style="background:{ai_bg}; border:1px solid {ai_color}55; border-left:7px solid {ai_color}; border-radius:8px; padding:18px 20px; margin:16px 0 18px; height:{panel_height}px; overflow-y:auto; box-sizing:border-box;">
                <div style="display:flex; justify-content:space-between; gap:14px; align-items:flex-start; flex-wrap:wrap;">
                    <div>
                        <div style="color:#94A3B8; font-size:0.72rem; font-weight:900; text-transform:uppercase; letter-spacing:.04em;">Analista IA Macro Global</div>
                        <div style="color:{ai_color}; font-size:1.35rem; font-weight:950; margin-top:3px;">{ai_label}</div>
                    </div>
                    <div style="text-align:right; color:#94A3B8; font-size:0.75rem;">{sanitize_text(str(ai_data.get('updated_at', '---')))}</div>
                </div>
                <div style="color:#94A3B8; font-size:0.7rem; font-weight:900; text-transform:uppercase; letter-spacing:.04em; margin-top:14px;">Historico das ultimas 5 analises</div>
                <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:7px;">{''.join(history_items)}</div>
                <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:10px;">{''.join(meta_chips)}</div>
                <div style="color:#E5E7EB; font-size:0.94rem; line-height:1.52; margin-top:12px;">{sanitize_text(ai_data.get('insight', '')).replace(chr(10), '<br>')}</div>
            </section>
        """

    if st.session_state.get("market_report_last_generated"):
        generated = st.session_state["market_report_last_generated"]
        if isinstance(generated, dict) and generated not in reports:
            reports.append(generated)

    if not reports:
        if ai_card_html:
            st.markdown(ai_card_html, unsafe_allow_html=True)
        st.info("Nenhum Market Report registrado para hoje ainda.")
        return

    slot_order = {"manha": 1, "tarde": 2, "noite": 3}
    reports = sorted(reports, key=lambda item: slot_order.get(item.get("slot"), 99))
    latest = reports[-1]

    panel_height = 920
    report_header_html = f"""
        <div style="background:#0A0A0A; border:1px solid #1a1a1a; border-top:4px solid #FF9800; padding:18px 20px; border-radius:8px; margin:0 0 14px;">
            <div style="display:flex; justify-content:space-between; gap:15px; align-items:flex-start; margin-bottom:12px; flex-wrap:wrap;">
                <div>
                    <div style="color:#94A3B8; font-size:0.72rem; font-weight:900; text-transform:uppercase; letter-spacing:.04em;">Ultimo report</div>
                    <h3 style="margin:3px 0 0; color:#FF9800; font-family:'Inter', sans-serif;">{sanitize_text(latest.get('slot_label', 'Market Report')).upper()}</h3>
                </div>
                <span style="color:#777; font-size:0.75rem; font-family:'Roboto Mono', monospace;">{sanitize_text(latest.get('updated_at', '---'))} | {sanitize_text(latest.get('provider', 'IA'))}</span>
            </div>
        </div>
    """

    if ai_card_html:
        ai_col, report_col = st.columns([0.48, 0.52], gap="medium")
        with ai_col:
            st.markdown(ai_card_html, unsafe_allow_html=True)
        with report_col:
            with st.container(height=panel_height):
                st.markdown(report_header_html, unsafe_allow_html=True)
                st.markdown(latest.get("report", ""))
    else:
        st.markdown(report_header_html, unsafe_allow_html=True)
        with st.container():
            st.markdown(latest.get("report", ""))


@st.fragment(run_every=5)
def painel_inferior_rtd():
    """Parte inferior em tempo real (2s): Correlações e Escada."""
    dados = fetch_app_state_fast("dados_mercado")
    if not dados or (isinstance(dados, list) and len(dados) == 0):
        return

    data = dados[0] if isinstance(dados, list) else dados



    # 5. Escada de Níveis

    valid_ladder = []
    for row in data.get("escada") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        price = rtd_number(row[2], positive=True)
        variation = rtd_number(row[1])
        distance = rtd_number(row[3])
        if price is not None and variation is not None and distance is not None:
            valid_ladder.append((row[0], variation, price, distance))

    if valid_ladder:
        st.markdown("""<div style="background:#FF9800; color:#000; padding:5px 15px; font-weight:bold; border-radius:4px 4px 0; font-size:0.8rem; display:flex; justify-content:space-between;">
            <span>ESCADA DE NÍVEIS</span>
            <span>0,5% EM 0,5%</span>
        </div>""", unsafe_allow_html=True)
        
        html = '<div class="ladder-container" style="margin-top:0; border-top:none;">'
        html += '<div class="ladder-row ladder-header" style="grid-template-columns: 0.8fr 1fr 1.2fr 1.2fr 1fr;"><div>NÍVEL</div><div style="text-align:right;">Δ %</div><div style="text-align:right;">PREÇO</div><div style="text-align:right;">Δ P/ ÚLTIMO</div><div style="text-align:right;">MARCADOR</div></div>'
        
        last_price = rtd_number(data.get("last_price"), positive=True)
        last_price = last_price if last_price is not None else valid_ladder[0][2]
        precos_niveis = [row[2] for row in valid_ladder]
        preco_mais_proximo = min(precos_niveis, key=lambda x: abs(x - last_price))

        for row in valid_ladder:
            nivel, var_pct, preco, dist = row
            preco_val = preco
            is_highlight = abs(preco_val - preco_mais_proximo) < 0.1
            is_ajuste = "AJUSTE" in str(nivel).upper()
            row_class = "highlight-row" if is_highlight else ("ajuste-row" if is_ajuste else ("pos-row" if any(x in str(nivel) for x in ["+","1","2","3","4","5"]) else "neg-row"))
            marcador = "◀ PREÇO" if is_highlight else ""
            p_fmt = f"{preco_val:,.0f}".replace(",", ".")
            d_fmt = f"{dist:+,.0f}".replace(",", ".")
            v_fmt = f"{var_pct:+.1f}%".replace(".", ",")
            
            html += f'<div class="ladder-row {row_class}" style="grid-template-columns: 0.8fr 1fr 1.2fr 1.2fr 1fr;">'
            html += f'<div class="level-col">{nivel}</div>'
            html += f'<div class="delta-col" style="text-align:right;">{v_fmt}</div>'
            html += f'<div class="price-col" style="text-align:right;">{p_fmt}</div>'
            html += f'<div class="delta-col" style="text-align:right;">{d_fmt}</div>'
            html += f'<div style="text-align:right; font-size:0.7rem;">{marcador}</div>'
            html += '</div>'
        html += '</div>'
        st.markdown(html, unsafe_allow_html=True)
    elif data.get("escada"):
        st.warning("Escada indisponível: o Excel não enviou níveis numéricos válidos.")

@st.fragment(run_every=2)
def painel_topo_global():
    """Heatmap de indicadores globais no Terminal Global."""
    global_data = get_global_markets_data()
    if not global_data: return
    
    categories = global_data.get("categories", global_data)
    esc_html = html.escape

    st.markdown("""
    <style>
        .tg-heatmap-tabs {
            display: flex;
            align-items: center;
            gap: 6px;
            margin: 4px 0 8px;
            color: #94a3b8;
            font-family: "Roboto Mono", "Consolas", monospace;
        }
        .tg-heatmap-tab {
            border: 1px solid #334155;
            border-radius: 5px;
            padding: 5px 9px;
            font-size: 0.73rem;
            font-weight: 800;
        }
        .tg-heatmap-tab.active {
            background: #1e3a5f;
            color: #f8fafc;
            border-color: #60a5fa;
        }
        .tg-heatmap-tab.muted { border-color: transparent; }
        .tg-heatmap-grid {
            display: grid;
            gap: 4px;
            margin: 10px 0 18px;
        }
        .tg-heatmap-row {
            display: grid;
            grid-template-columns: 18px 1fr;
            gap: 4px;
            align-items: stretch;
            min-width: 0;
        }
        .tg-heatmap-label {
            writing-mode: vertical-rl;
            transform: rotate(180deg);
            display: flex;
            align-items: center;
            justify-content: center;
            background: #111827;
            color: #94a3b8;
            font-size: 0.72rem;
            font-weight: 900;
            border: 1px solid #273142;
            border-radius: 4px;
            text-transform: uppercase;
        }
        .tg-heatmap-card-grid {
            display: grid;
            grid-template-columns: repeat(8, minmax(112px, 1fr));
            gap: 4px;
            min-width: 0;
        }
        .tg-heatmap-card {
            position: relative;
            min-height: 86px;
            border: 1px solid rgba(255,255,255,0.15);
            border-radius: 3px;
            padding: 6px 6px 5px;
            color: #fff;
            font-family: "Roboto Mono", "Consolas", monospace;
            overflow: hidden;
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.08);
        }
        .tg-heatmap-card.up { background: linear-gradient(180deg, #21c45a 0%, #15803d 100%); }
        .tg-heatmap-card.down { background: linear-gradient(180deg, #ff3138 0%, #b91c1c 100%); }
        .tg-heatmap-card.flat {
            background: linear-gradient(180deg, #ffe600 0%, #d6b600 100%);
            color: #111827;
        }
        .tg-heatmap-card.tick-up { animation: tg-tick-up 1.25s ease-out; }
        .tg-heatmap-card.tick-down { animation: tg-tick-down 1.25s ease-out; }
        @keyframes tg-tick-up {
            0% { box-shadow: inset 0 0 0 2px #00ffc3, 0 0 14px rgba(0,255,195,.75); }
            100% { box-shadow: inset 0 1px 0 rgba(255,255,255,.08); }
        }
        @keyframes tg-tick-down {
            0% { box-shadow: inset 0 0 0 2px #ff4057, 0 0 14px rgba(255,64,87,.75); }
            100% { box-shadow: inset 0 1px 0 rgba(255,255,255,.08); }
        }
        .tg-heatmap-source {
            position: absolute;
            top: 5px;
            right: 5px;
            border-radius: 3px;
            padding: 1px 3px;
            background: rgba(15,23,42,.7);
            color: #cbd5e1;
            font-size: .5rem;
            font-weight: 900;
            line-height: 1.2;
        }
        .tg-heatmap-source.live { color: #00ffc3; }
        .tg-heatmap-symbol {
            font-size: 0.72rem;
            line-height: 1;
            font-weight: 900;
            text-transform: uppercase;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            text-shadow: 0 1px 1px rgba(0,0,0,0.25);
        }
        .tg-heatmap-price {
            font-size: 1.35rem;
            line-height: 1.05;
            font-weight: 950;
            margin-top: 4px;
            white-space: nowrap;
        }
        .tg-heatmap-range {
            display: grid;
            grid-template-columns: 1fr auto;
            gap: 4px;
            margin-top: 5px;
            font-size: 0.66rem;
            line-height: 1.1;
            font-weight: 800;
        }
        .tg-heatmap-low {
            display: inline-block;
            background: #ffe600;
            color: #111827;
            border: 1px solid rgba(0,0,0,0.22);
            padding: 0 3px;
            border-radius: 2px;
            margin-top: 2px;
        }
        .tg-heatmap-change {
            text-align: right;
            font-size: 0.72rem;
            font-weight: 950;
            white-space: nowrap;
        }
        @media (max-width: 900px) {
            .tg-heatmap-card-grid { grid-template-columns: repeat(3, minmax(98px, 1fr)); }
        }
        @media (max-width: 640px) {
            .tg-heatmap-card-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
            .tg-heatmap-tabs { overflow-x: auto; padding-bottom: 4px; }
        }
    </style>
    """, unsafe_allow_html=True)

    def find_category(name):
        if name in categories:
            return categories.get(name)
        normalized = name.split(" ", 1)[-1].lower()
        for key, value in categories.items():
            if str(key).split(" ", 1)[-1].lower() == normalized:
                return value
        return []

    def assets_from(category_name):
        assets = find_category(category_name)
        return assets if isinstance(assets, list) else []

    def fmt_num(value):
        try:
            value_float = float(value)
            if abs(value_float) >= 10:
                return f"{value_float:.2f}"
            return f"{value_float:.4f}"
        except Exception:
            return "---"

    indices_assets = assets_from("📊 ÍNDICES")
    fx_assets = assets_from("💱 MOEDAS / FOREX")
    etf_assets = assets_from("🇺🇸 ETFs SETORIAIS")
    emerg_assets = assets_from("🌏 EMERGENTES & BRASIL")
    bond_assets = assets_from("🇺🇸 TREASURIES (YIELDS)")
    di_assets = assets_from("🇧🇷 DI FUTURO")
    commodity_assets = assets_from("🛢️ COMMODITIES & CRIPTO")
    commodity_names = {str(asset.get("name", "")).upper(): asset for asset in commodity_assets}
    display_groups = [
        ("Indices", indices_assets),
        ("Energy", [commodity_names[name] for name in ["BRENT OIL", "WTI OIL", "NATURAL GAS"] if name in commodity_names]),
        ("Sectors", etf_assets),
        ("Bonds", bond_assets),
        ("DI BR", di_assets),
        ("Metals", [commodity_names[name] for name in ["GOLD", "SILVER", "COPPER", "PLATINUM", "PALLADIUM"] if name in commodity_names]),
        ("Crypto", [commodity_names[name] for name in ["BITCOIN", "ETHEREUM", "SOLANA"] if name in commodity_names]),
        ("Currencies", fx_assets),
        ("Emerg", emerg_assets),
    ]
    tabs = ["All", "Indices", "Energy", "Bonds", "DI BR", "Sectors", "Metals", "Crypto", "Currencies"]
    tab_html = "".join(
        f"<span class='tg-heatmap-tab {'active' if tab == 'All' else 'muted'}'>{esc_html(tab)}</span>"
        for tab in tabs
    )
    rows = []
    live_state = st.session_state.setdefault("tg_heatmap_live_prices", {})
    tick_now = time.monotonic()
    live_assets = 0
    total_assets = 0
    for label, assets in display_groups:
        if not assets:
            continue
        cards = []
        for asset in assets:
            name = esc_html(str(asset.get("name", "---")))
            total_assets += 1
            price = fmt_num(asset.get("price"))
            quote_age = asset.get("age_seconds")
            try:
                quote_age = float(quote_age)
            except (TypeError, ValueError):
                quote_age = float("inf")
            is_live = bool(asset.get("is_realtime")) and quote_age <= 20
            if is_live:
                live_assets += 1
            high_low_is_stale = bool(asset.get("high_low_source"))
            high = "---" if is_live and high_low_is_stale else fmt_num(asset.get("high", asset.get("price")))
            low = "---" if is_live and high_low_is_stale else fmt_num(asset.get("low", asset.get("price")))
            try:
                change_value = float(asset.get("change", 0))
                change = f"{change_value:+.2f}%"
                change_class = "up" if change_value > 0 else "down" if change_value < 0 else "flat"
            except Exception:
                change = "---"
                change_class = "flat"
            symbol = str(asset.get("symbol") or asset.get("name") or "")
            tick_class = ""
            try:
                live_price = float(asset.get("price"))
            except (TypeError, ValueError):
                live_price = 0.0
            if is_live and live_price > 0:
                previous = live_state.get(symbol, {})
                previous_price = previous.get("price")
                if isinstance(previous_price, (int, float)) and abs(live_price - previous_price) > max(abs(previous_price) * 1e-8, 1e-10):
                    direction = "up" if live_price > previous_price else "down"
                    live_state[symbol] = {"price": live_price, "direction": direction, "until": tick_now + 1.35}
                else:
                    state = previous if isinstance(previous, dict) else {}
                    if not isinstance(previous_price, (int, float)):
                        state = {"price": live_price, "direction": "", "until": 0.0}
                        live_state[symbol] = state
                state = live_state.get(symbol, {})
                if tick_now < float(state.get("until") or 0):
                    tick_class = f" tick-{state.get('direction')}"
            source_name = str(asset.get("source") or "Snapshot")
            source_badge = "WS" if is_live else "WS…" if asset.get("realtime_pending") else (
                "YF" if "yahoo" in source_name.lower()
                else "TV" if "tradingview" in source_name.lower()
                else "FRED" if "fred" in source_name.lower()
                else "REST" if source_name != "Snapshot" else "SNAP"
            )
            tooltip_parts = [source_name]
            if asset.get("source_symbol"):
                tooltip_parts.append(str(asset["source_symbol"]))
            if asset.get("market_type"):
                tooltip_parts.append(str(asset["market_type"]))
            if asset.get("mapping_note"):
                tooltip_parts.append(str(asset["mapping_note"]))
            if asset.get("change_basis"):
                tooltip_parts.append(f"Base da variação: {asset['change_basis']}")
            if is_live:
                tooltip_parts.append(f"Tick recebido há {max(0, int(quote_age))}s")
            elif asset.get("realtime_pending_instrument"):
                tooltip_parts.append(f"Aguardando {asset['realtime_pending_instrument']}")
            card_title = esc_html(" | ".join(tooltip_parts))
            cards.append(
                f"<article class='tg-heatmap-card {change_class}{tick_class}' title='{card_title}'>"
                f"<span class='tg-heatmap-source {'live' if is_live else ''}'>{source_badge}</span>"
                f"<div class='tg-heatmap-symbol'>{name}</div>"
                f"<div class='tg-heatmap-price'>{price}</div>"
                f"<div class='tg-heatmap-range'>"
                f"<div><div>H {high}</div><div class='tg-heatmap-low'>L {low}</div></div>"
                f"<div class='tg-heatmap-change'>{change}</div>"
                f"</div>"
                f"</article>"
            )
        rows.append(
            f"<section class='tg-heatmap-row'>"
            f"<div class='tg-heatmap-label'>{esc_html(label)}</div>"
            f"<div class='tg-heatmap-card-grid'>{''.join(cards)}</div>"
            f"</section>"
        )

    st.markdown("#### 🌎 INDICADORES GLOBAIS")
    live_caption = f"WEBSOCKET {live_assets}/{total_assets} · interface atualiza a cada 2s" if live_assets else f"SEM TICKS AO VIVO · {total_assets} ativos no snapshot"
    st.markdown(
        f"<div class='tg-heatmap-tabs'>{tab_html}<span style='margin-left:auto;color:{'#00ffc3' if live_assets else '#f5b942'};font-size:.62rem;'>{esc_html(live_caption)}</span></div><div class='tg-heatmap-grid'>{''.join(rows)}</div>",
        unsafe_allow_html=True,
    )


def render_source_health_panel():
    """Mostra a saude das fontes sem disparar novas chamadas externas."""
    health = get_source_health(max_age_seconds=1800)
    lse_diag = fetch_app_state_cached("lse_diagnostics")
    if isinstance(lse_diag, dict):
        summary = lse_diag.get("summary") if isinstance(lse_diag.get("summary"), dict) else {}
        health = dict(health or {})
        status = str(lse_diag.get("status") or "error")
        if status == "empty":
            status = "stale"
        health["London API"] = {
            "name": "London API",
            "status": status if status in {"ok", "stale", "error", "disabled"} else "error",
            "message": lse_diag.get("message") or "Diagnostico London.",
            "rows": summary.get("ok"),
            "source": "app_state.lse_diagnostics",
            "updated_at": lse_diag.get("updated_at"),
            "updated_ts": pd.Timestamp(lse_diag.get("updated_at")).timestamp() if lse_diag.get("updated_at") else 0,
        }
    if not health:
        return

    order = [
        "London API",
        "Yahoo Finance",
        "Mercados Globais Cache",
        "Biquote Calendar",
        "Investing Calendar",
        "Calendario Cache",
        "Financial Juice RSS",
        "Financial Juice Cache",
        "FRED",
        "Lightweight Yahoo",
        "Lightweight BCB",
    ]
    labels = {
        "London API": "London API",
        "Yahoo Finance": "Yahoo",
        "Mercados Globais Cache": "Mercados cache",
        "Biquote Calendar": "Calendário API",
        "Investing Calendar": "Investing",
        "Calendario Cache": "Calendario cache",
        "Financial Juice RSS": "NEWS",
        "Financial Juice Cache": "NEWS cache",
        "FRED": "FRED",
        "Lightweight Yahoo": "LW Yahoo",
        "Lightweight BCB": "LW BCB",
    }
    status_label = {"ok": "online", "stale": "cache", "error": "erro", "disabled": "off"}

    def fmt_age(seconds):
        try:
            seconds = int(seconds)
        except Exception:
            return "--"
        if seconds < 60:
            return f"{seconds}s"
        if seconds < 3600:
            return f"{seconds // 60}min"
        return f"{seconds // 3600}h"

    items = []
    for name in order:
        item = health.get(name)
        if not item:
            continue
        status = str(item.get("status", "error"))
        rows = item.get("rows")
        rows_text = f" | {rows}" if rows is not None else ""
        msg = html.escape(str(item.get("message") or ""))
        label = html.escape(labels.get(name, name))
        status_safe = html.escape(status)
        state_text = html.escape(status_label.get(status, status))
        rows_safe = html.escape(rows_text)
        age_text = fmt_age(item.get("age_seconds", 0))
        items.append(
            f'<div class="source-health-pill {status_safe}" title="{msg}">'
            f'<span class="source-dot"></span>'
            f'<strong>{label}</strong>'
            f'<em>{state_text} | {age_text}{rows_safe}</em>'
            f'</div>'
        )
    if not items:
        return

    st.markdown(
        f"""<style>
          .source-health-wrap {{
            display:flex; align-items:center; gap:8px; flex-wrap:wrap;
            margin:4px 0 14px; padding:8px 10px;
            border:1px solid rgba(148,163,184,.20); border-radius:8px;
            background:rgba(15,23,42,.56);
            font-family:"Roboto Mono","Consolas",monospace;
          }}
          .source-health-title {{
            color:#94a3b8; font-size:.68rem; font-weight:900;
            letter-spacing:.08em; text-transform:uppercase; margin-right:3px;
          }}
          .source-health-pill {{
            display:flex; align-items:center; gap:6px;
            border:1px solid rgba(148,163,184,.22); border-radius:999px;
            padding:4px 8px; background:rgba(2,6,23,.54);
            color:#cbd5e1; font-size:.68rem; line-height:1;
          }}
          .source-health-pill strong {{ color:#f8fafc; font-size:.68rem; }}
          .source-health-pill em {{ color:#94a3b8; font-style:normal; }}
          .source-health-pill.ok {{ border-color:rgba(34,197,94,.36); }}
          .source-health-pill.stale {{ border-color:rgba(255,152,0,.42); }}
          .source-health-pill.error {{ border-color:rgba(255,75,75,.48); }}
          .source-health-pill.disabled {{ opacity:.72; }}
          .source-dot {{ width:7px; height:7px; border-radius:999px; background:#94a3b8; }}
          .source-health-pill.ok .source-dot {{ background:#22c55e; box-shadow:0 0 9px rgba(34,197,94,.7); }}
          .source-health-pill.stale .source-dot {{ background:#ff9800; box-shadow:0 0 9px rgba(255,152,0,.65); }}
          .source-health-pill.error .source-dot {{ background:#ff4b4b; box-shadow:0 0 9px rgba(255,75,75,.7); }}
        </style><div class="source-health-wrap"><span class="source-health-title">Saude das fontes</span>{''.join(items)}</div>""",
        unsafe_allow_html=True,
    )


@st.cache_data(ttl=300, show_spinner=False)
def get_yield_curve_regime_cached(global_data):
    from execution.yield_curve_regime import analyze_yield_curve_regime

    return analyze_yield_curve_regime(global_data)


def render_yield_curve_regime_panel():
    """Painel local de interpretacao da curva de juros americana."""
    global_data = get_global_markets_data()
    if not global_data:
        return

    try:
        analysis = get_yield_curve_regime_cached(global_data)
    except Exception as exc:
        st.info(f"Curva de juros americana indisponivel no momento: {exc}")
        return

    data = analysis.get("data", {})
    regime = analysis.get("regime", "Neutro")
    confidence = analysis.get("confidence", "Baixo")
    bias = analysis.get("operational_bias", "Neutro")
    impacts = analysis.get("impacts", {})
    esc = html.escape

    regime_class = "neutral"
    if "Bear" in regime or "Parallel Up" in regime or "Risk-off" in bias:
        regime_class = "off"
    elif "Bull" in regime or "Parallel Down" in regime or "Risk-on" in bias:
        regime_class = "on"

    def fmt_yield(key):
        val = data.get(key)
        chg = data.get(f"{key}_change_bps")
        if val is None:
            return "---", "---"
        chg_txt = "---" if chg is None else f"{float(chg):+.1f} bps"
        return f"{float(val):.2f}%", chg_txt

    def fmt_spread(key):
        val = data.get(key)
        chg = data.get(f"{key}_change_bps")
        if val is None:
            return "---", "---"
        chg_txt = "---" if chg is None else f"{float(chg):+.1f} bps"
        return f"{float(val):+.2f} pp", chg_txt

    yield_cards = []
    for label, key in [("2Y", "us02y"), ("5Y", "us05y"), ("10Y", "us10y"), ("30Y", "us30y")]:
        value, change = fmt_yield(key)
        yield_cards.append(
            f"<div class='yc-mini'><span>{label}</span><strong>{value}</strong><small>{change}</small></div>"
        )

    spread_10_2, spread_10_2_chg = fmt_spread("spread_10y_2y")
    spread_30_5, spread_30_5_chg = fmt_spread("spread_30y_5y")
    impact_html = "".join(
        f"<span class='yc-chip'><b>{esc(str(asset))}</b> {esc(str(view))}</span>"
        for asset, view in impacts.items()
    )

    st.markdown(
        f"""
        <style>
            .yc-panel {{
                border: 1px solid #263247;
                background: linear-gradient(180deg, #0b1220 0%, #090d14 100%);
                border-radius: 8px;
                padding: 16px 18px;
                margin: 2px 0 18px;
                color: #E5E7EB;
                box-shadow: 0 10px 28px rgba(0,0,0,0.22);
            }}
            .yc-head {{
                display: flex;
                justify-content: space-between;
                gap: 12px;
                align-items: flex-start;
                flex-wrap: wrap;
                margin-bottom: 12px;
            }}
            .yc-kicker {{
                color: #93A4B8;
                font: 800 0.72rem "Roboto Mono", monospace;
                text-transform: uppercase;
                letter-spacing: .03em;
            }}
            .yc-title {{
                font-size: 2rem;
                line-height: 1.02;
                font-weight: 950;
                color: #F8FAFC;
                margin-top: 5px;
                text-transform: uppercase;
                letter-spacing: 0;
                text-shadow: 0 0 22px rgba(96,165,250,.22);
            }}
            .yc-badge {{
                border-radius: 8px;
                padding: 11px 14px;
                font-weight: 950;
                text-align: right;
                min-width: 230px;
                border: 2px solid #334155;
                background: #111827;
                box-shadow: inset 0 1px 0 rgba(255,255,255,.06), 0 0 22px rgba(0,0,0,.20);
            }}
            .yc-badge.on {{
                color: #00FFA3;
                border-color: rgba(0,255,163,.72);
                background: linear-gradient(180deg, rgba(0,255,163,.16), #0f1724);
            }}
            .yc-badge.off {{
                color: #FF4B4B;
                border-color: rgba(255,75,75,.8);
                background: linear-gradient(180deg, rgba(255,75,75,.18), #0f1724);
            }}
            .yc-badge.neutral {{
                color: #FFD166;
                border-color: rgba(255,209,102,.75);
                background: linear-gradient(180deg, rgba(255,209,102,.16), #0f1724);
            }}
            .yc-badge-main {{
                font-size: 1.45rem;
                line-height: 1.1;
                margin-top: 3px;
                text-transform: uppercase;
            }}
            .yc-grid {{
                display: grid;
                grid-template-columns: repeat(6, minmax(0, 1fr));
                gap: 8px;
                margin: 10px 0 12px;
            }}
            .yc-mini {{
                border: 1px solid #1f2a3a;
                background: #0f1724;
                border-radius: 7px;
                padding: 8px 10px;
                min-height: 72px;
            }}
            .yc-mini span, .yc-mini small {{
                display:block;
                color:#94A3B8;
                font-size:.72rem;
                font-weight:800;
            }}
            .yc-mini strong {{
                display:block;
                color:#F8FAFC;
                font-size:1.08rem;
                margin:4px 0 2px;
            }}
            .yc-reading {{
                color: #CBD5E1;
                line-height: 1.45;
                font-size: 1rem;
                margin: 10px 0 12px;
                border-left: 4px solid #60A5FA;
                padding: 9px 12px;
                background: rgba(15,23,36,.78);
                border-radius: 6px;
            }}
            .yc-chips {{
                display:flex;
                flex-wrap:wrap;
                gap:6px;
                margin-top: 10px;
            }}
            .yc-chip {{
                border:1px solid #2b3b52;
                background:#111827;
                color:#CBD5E1;
                border-radius:5px;
                padding:5px 7px;
                font-size:.75rem;
                font-weight:800;
            }}
            .yc-footer {{
                margin-top: 10px;
                border-top: 1px solid #1f2a3a;
                padding-top: 9px;
                color:#F8FAFC;
                font-size:.86rem;
                font-weight:800;
            }}
            @media (max-width: 980px) {{
                .yc-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
            }}
        </style>
        <section class="yc-panel">
            <div class="yc-head">
                <div>
                    <div class="yc-kicker">Curva de juros americana | IA local TTS</div>
                    <div class="yc-title">{esc(regime)}</div>
                    <div style="color:#94A3B8; font-size:.78rem; margin-top:3px;">Fonte: {esc(str(analysis.get('source', '---')))} | confianca {esc(confidence)}</div>
                </div>
                <div class="yc-badge {regime_class}">
                    <div style="font-size:.72rem; color:#94A3B8;">Vies operacional</div>
                    <div class="yc-badge-main">{esc(bias)}</div>
                </div>
            </div>
            <div class="yc-grid">
                {''.join(yield_cards)}
                <div class="yc-mini"><span>10Y - 2Y</span><strong>{spread_10_2}</strong><small>{spread_10_2_chg}</small></div>
                <div class="yc-mini"><span>30Y - 5Y</span><strong>{spread_30_5}</strong><small>{spread_30_5_chg}</small></div>
            </div>
            <div class="yc-reading">{esc(str(analysis.get('macro_reading', '')))}</div>
            <div class="yc-chips">{impact_html}</div>
            <div class="yc-footer">{esc(str(analysis.get('trader_sentence', '')))}</div>
        </section>
        """,
        unsafe_allow_html=True,
    )


def render_koyfin_embed(koyfin_url, title="Koyfin Embed | Macro View"):
    """Renderiza um iframe compartilhado do Koyfin como bloco visual isolado."""
    embed_html = """
        <style>
            html, body {
                margin: 0;
                padding: 0;
                background: transparent;
                overflow: hidden;
            }
            .koyfin-embed-card {
                border: 1px solid #263247;
                background: linear-gradient(180deg, #0b1220 0%, #090d14 100%);
                border-radius: 8px;
                padding: 12px 12px 14px;
                margin: 0;
                color: #E5E7EB;
                box-shadow: 0 10px 28px rgba(0,0,0,0.22);
                box-sizing: border-box;
                height: 470px;
            }
            .koyfin-embed-title {
                color: #93A4B8;
                font: 800 0.72rem "Roboto Mono", monospace;
                text-transform: uppercase;
                letter-spacing: .03em;
                margin-bottom: 9px;
            }
            .koyfin-frame {
                width: 100%;
                height: 420px;
                border: 0;
                border-radius: 6px;
                background: #05070c;
            }
        </style>
        <section class="koyfin-embed-card">
            <div class="koyfin-embed-title">__KOYFIN_TITLE__</div>
            <iframe class="koyfin-frame" src="__KOYFIN_URL__" frameborder="0" loading="lazy"></iframe>
        </section>
        """.replace("__KOYFIN_URL__", koyfin_url).replace("__KOYFIN_TITLE__", html.escape(title))
    components.html(
        embed_html,
        height=470,
        scrolling=False,
    )


def render_koyfin_terminal_global_embed():
    """Embed compartilhado do Koyfin no Terminal Global."""
    render_koyfin_embed(
        "https://app.koyfin.com/share/371c5db6a3/simple",
        "Koyfin Embed | Macro View",
    )


def render_koyfin_terminal_trading_embed():
    """Embed compartilhado do Koyfin ao lado do Regime de Juros."""
    render_koyfin_embed(
        "https://app.koyfin.com/share/67d3b6e906/simple",
        "Koyfin Embed | Regime de Juros",
    )


@st.fragment(run_every=30)
def painel_corpo_global():
    """Tabelas detalhadas de mercados globais."""
    global_data = get_global_markets_data()
    if not global_data: return
    
    categories = global_data.get("categories", global_data)

    def styled_change_dataframe(df):
        def color_change(val):
            try:
                v = float(val)
                color = '#00FFA3' if v >= 0 else '#FF4B4B'
                return f'color: {color}; font-weight: bold'
            except Exception:
                return ''

        styler = df.style
        if hasattr(styler, "map"):
            return styler.map(color_change, subset=['Var %'])
        return styler.applymap(color_change, subset=['Var %'])
    
    st.markdown("---")
    # Organizar em colunas de 2 para economizar espaço
    cat_names = list(categories.keys())
    for i in range(0, len(cat_names), 2):
        c1, c2 = st.columns(2)
        with c1:
            cat = cat_names[i]
            st.markdown(f"##### {cat}")
            assets = categories[cat]
            df = pd.DataFrame(assets)[['name', 'price', 'change']]
            df.columns = ['Ativo', 'Preço', 'Var %']
            def color_change(val):
                try: 
                    v = float(val)
                    color = '#00FFA3' if v >= 0 else '#FF4B4B'
                    return f'color: {color}; font-weight: bold'
                except: return ''
            st.dataframe(styled_change_dataframe(df), hide_index=True, use_container_width=True)
        
        if i + 1 < len(cat_names):
            with c2:
                cat = cat_names[i+1]
                st.markdown(f"##### {cat}")
                assets = categories[cat]
                df = pd.DataFrame(assets)[['name', 'price', 'change']]
                df.columns = ['Ativo', 'Preço', 'Var %']
                st.dataframe(styled_change_dataframe(df), hide_index=True, use_container_width=True)

def pagina_terminal_bloomberg():
    """Pagina do Terminal Bloomberg de noticias com atualizacao leve e cacheada."""
    def esc(value) -> str:
        return html.escape(str(value or ""), quote=True)

    def news_title(item) -> str:
        return item.get("title_en") or item.get("title") or item.get("title_pt") or "---"

    def news_summary(item) -> str:
        summary = item.get("summary") or item.get("description") or ""
        return "" if summary == news_title(item) else summary

    def infer_tags(item) -> list[str]:
        text = f"{news_title(item)} {news_summary(item)}".lower()
        rules = [
            ("Fed", ["fed", "fomc", "powell"]),
            ("Inflação", ["inflação", "inflation", "cpi", "pce"]),
            ("Títulos dos EUA", ["treasury", "treasuries", "yield", "yields", "títulos"]),
            ("Índices dos EUA", ["s&p", "nasdaq", "dow", "índices", "stocks", "ações"]),
            ("USD", ["dólar", "dollar", "usd", "dxy"]),
            ("Energia", ["petróleo", "oil", "crude", "brent", "wti"]),
            ("Geopolítica", ["irã", "iran", "israel", "ataque", "war", "guerra"]),
            ("China", ["china", "pboc", "yuan"]),
            ("Brasil", ["brasil", "bcb", "copom", "real", "ibovespa"]),
        ]
        tags = [label for label, needles in rules if any(needle in text for needle in needles)]
        return tags[:4] or ["Macro"]

    def market_impact(item):
        text = f"{news_title(item)} {news_summary(item)}".lower()
        source = str(item.get("source", "")).lower()
        score = 0
        reasons = []

        rules = [
            (5, "Banco Central", ["fed", "fomc", "powell", "williams", "jefferson", "musalem", "bce", "ecb", "boj", "boe", "copom", "bcb", "juros", "taxa de juros", "interest rate"]),
            (5, "Inflação", ["cpi", "pce", "ppi", "inflação", "inflation", "núcleo", "core prices"]),
            (4, "Treasuries", ["treasury", "treasuries", "yield", "yields", "títulos dos eua", "rendimentos"]),
            (4, "USD", ["dólar", "dollar", "usd", "dxy", "forex", "câmbio"]),
            (4, "Energia", ["petróleo", "oil", "crude", "brent", "wti", "opep", "opec", "hormuz"]),
            (4, "Geopolítica", ["irã", "iran", "israel", "china", "russia", "rússia", "guerra", "war", "ataque", "missile", "sanções"]),
            (4, "Dados Macro", ["payroll", "emprego", "jobs", "jobless", "gdp", "pib", "retail sales", "pmi", "ism"]),
            (3, "Bolsas", ["s&p", "nasdaq", "dow", "stocks", "ações", "índices", "futuros"]),
            (3, "Emergentes", ["brazil", "brasil", "real", "ibovespa", "ewz", "eem", "china", "yuan"]),
            (3, "Cripto", ["bitcoin", "crypto", "ethereum", "cripto"]),
        ]

        for weight, label, keywords in rules:
            if any(keyword in text for keyword in keywords):
                score += weight
                reasons.append(label)

        if any(word in text for word in ["breaking", "urgente", "alerta", "unexpected", "surpresa", "forecast", "previsão", "acima do esperado", "abaixo do esperado"]):
            score += 3
            reasons.append("Surpresa")

        if any(name in source for name in ["financial", "reuters", "bloomberg", "cnbc"]):
            score += 1

        unique_reasons = []
        for reason in reasons:
            if reason not in unique_reasons:
                unique_reasons.append(reason)

        if score >= 12:
            return "critical", "URGENTE", unique_reasons[:4]
        if score >= 8:
            return "high", "ALTO IMPACTO", unique_reasons[:3]
        if score >= 4:
            return "medium", "IMPACTO MEDIO", unique_reasons[:3]
        return "low", "BAIXO IMPACTO", unique_reasons[:2]
    
    # CSS Customizado Exclusivo para o Terminal Bloomberg
    st.markdown("""
    <style>
        .bb-terminal-container {
            background-color: #000000 !important;
            color: #00FF00 !important;
            font-family: 'Consolas', 'Courier New', monospace !important;
            padding: 1.5rem;
            border-radius: 8px;
            border: 2px solid #222222;
            margin-bottom: 20px;
        }
        
        .bb-ticker-bar {
            background-color: #000000;
            border: 1px solid #222222;
            padding: 0.5rem;
            border-radius: 6px;
            display: flex;
            overflow-x: auto;
            white-space: nowrap;
            margin-bottom: 15px;
            font-family: 'Consolas', monospace;
            font-size: 0.8rem;
        }
        
        .bb-ticker-item {
            margin-right: 1.5rem;
            display: inline-block;
        }
        
        .bb-ticker-up {
            color: #00FFA3 !important;
            font-weight: bold;
        }
        
        .bb-ticker-down {
            color: #FF4B4B !important;
            font-weight: bold;
        }

        .bb-quote-grid {
            display: grid;
            gap: 4px;
            margin: 10px 0 18px;
        }

        .bb-quote-panel {
            display: grid;
            grid-template-columns: 18px 1fr;
            gap: 4px;
            align-items: stretch;
            min-width: 0;
        }

        .bb-quote-title {
            writing-mode: vertical-rl;
            transform: rotate(180deg);
            display: flex;
            align-items: center;
            justify-content: center;
            background: #111827;
            color: #94a3b8;
            font-family: "Inter", "Segoe UI", Arial, sans-serif;
            font-size: 0.72rem;
            font-weight: 900;
            letter-spacing: 0;
            margin: 0;
            border: 1px solid #273142;
            border-radius: 4px;
            text-transform: uppercase;
        }

        .bb-quote-card-grid {
            display: grid;
            grid-template-columns: repeat(8, minmax(112px, 1fr));
            gap: 4px;
            min-width: 0;
        }

        .bb-quote-card {
            min-height: 86px;
            border: 1px solid rgba(255,255,255,0.15);
            border-radius: 3px;
            padding: 6px 6px 5px;
            color: #fff;
            font-family: "Roboto Mono", "Consolas", monospace;
            overflow: hidden;
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.08);
        }

        .bb-quote-card.up {
            background: linear-gradient(180deg, #21c45a 0%, #15803d 100%);
        }

        .bb-quote-card.down {
            background: linear-gradient(180deg, #ff3138 0%, #b91c1c 100%);
        }

        .bb-quote-card.flat {
            background: linear-gradient(180deg, #5f5362 0%, #3f3947 100%);
        }

        .bb-quote-symbol {
            font-size: 0.72rem;
            line-height: 1;
            font-weight: 900;
            text-transform: uppercase;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            text-shadow: 0 1px 1px rgba(0,0,0,0.25);
        }

        .bb-quote-freshness {
            margin-top: 3px;
            color: rgba(255,255,255,0.82);
            font-family: "Inter", "Segoe UI", Arial, sans-serif;
            font-size: 0.58rem;
            line-height: 1.15;
            font-weight: 700;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        .bb-quote-card.stale {
            border-color: #FBBF24;
            box-shadow: inset 0 0 0 1px rgba(251,191,36,0.32);
        }

        .bb-quote-card.unknown-time .bb-quote-freshness {
            color: #FDE68A;
        }

        .bb-quote-price {
            font-size: 1.35rem;
            line-height: 1.05;
            font-weight: 950;
            letter-spacing: -0.02em;
            margin-top: 4px;
            white-space: nowrap;
        }

        .bb-quote-range {
            display: grid;
            grid-template-columns: 1fr auto;
            gap: 4px;
            margin-top: 5px;
            font-size: 0.66rem;
            line-height: 1.1;
            font-weight: 800;
        }

        .bb-quote-low {
            display: inline-block;
            background: #ffe600;
            color: #111827;
            border: 1px solid rgba(0,0,0,0.22);
            padding: 0 3px;
            border-radius: 2px;
            margin-top: 2px;
        }

        .bb-quote-change {
            text-align: right;
            font-size: 0.72rem;
            font-weight: 950;
            white-space: nowrap;
        }

        .bb-quote-tabs {
            display: flex;
            align-items: center;
            gap: 6px;
            margin: 4px 0 8px;
            color: #94a3b8;
            font-family: "Roboto Mono", "Consolas", monospace;
        }

        .bb-quote-tab {
            border: 1px solid #334155;
            border-radius: 5px;
            padding: 5px 9px;
            font-size: 0.73rem;
            font-weight: 800;
        }

        .bb-quote-tab.active {
            background: #1e3a5f;
            color: #f8fafc;
            border-color: #60a5fa;
        }

        .bb-quote-tab.muted {
            border-color: transparent;
        }

        .bb-news-feed {
            position: sticky;
            top: 0.75rem;
            max-height: calc(100vh - 225px);
            min-height: 420px;
            overflow-y: auto;
            background: #090d12;
            border: 1px solid #263443;
            border-radius: 7px;
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.03);
        }

        .bb-feed-header {
            position: sticky;
            top: 0;
            z-index: 2;
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 7px 10px;
            background: #151f2a;
            border-bottom: 1px solid #283544;
            color: #9aa6b2;
            font-family: "Consolas", monospace;
            font-size: 0.75rem;
            text-transform: uppercase;
        }

        .bb-live-pill {
            display: inline-flex;
            align-items: center;
            gap: 5px;
            color: #00FFA3;
            font-weight: 800;
        }

        .bb-news-card {
            position: relative;
            display: grid;
            grid-template-columns: 6px 34px minmax(0, 1fr) 22px;
            gap: 9px;
            padding: 9px 10px 8px 0;
            min-height: 64px;
            background: #18222d;
            border-bottom: 1px solid #0c1218;
            color: #d8dee7;
            font-family: "Inter", "Segoe UI", Arial, sans-serif;
        }

        .bb-news-card.bb-featured {
            background: #1f3141;
            min-height: 124px;
        }

        .bb-news-rail {
            width: 6px;
            align-self: stretch;
            background: #34495e;
        }

        .bb-news-card.bb-impact-high {
            background: #2a181b;
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.03), 0 0 0 1px rgba(255,59,48,0.18);
        }

        .bb-news-card.bb-impact-critical {
            background: linear-gradient(90deg, #3a090b 0%, #211216 100%);
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.05), 0 0 0 1px rgba(255,59,48,0.45), 0 0 18px rgba(255,59,48,0.12);
        }

        .bb-news-card.bb-impact-medium {
            background: #261f12;
            box-shadow: inset 0 1px 0 rgba(255,255,255,0.03), 0 0 0 1px rgba(255,153,0,0.14);
        }

        .bb-news-card.bb-monitored {
            outline: 1px solid rgba(37, 214, 220, 0.72);
            outline-offset: -1px;
        }

        .bb-news-card.bb-monitored .bb-news-rail {
            background: #19c9d2;
        }

        .bb-watch-badge {
            display: inline-flex;
            align-items: center;
            border: 1px solid rgba(37, 214, 220, 0.55);
            border-radius: 4px;
            padding: 1px 5px;
            background: rgba(8, 95, 105, 0.38);
            color: #62f0ee;
            font-size: 0.64rem;
            font-weight: 900;
            line-height: 1.4;
        }

        .bb-news-card.bb-impact-critical .bb-news-rail {
            background: #ff1f1f;
        }

        .bb-news-card.bb-impact-high .bb-news-rail {
            background: #ff3b30;
        }

        .bb-news-card.bb-impact-medium .bb-news-rail {
            background: #ff9900;
        }

        .bb-news-card.bb-impact-critical .bb-news-title {
            color: #ffeded;
            font-weight: 950;
            text-shadow: 0 0 10px rgba(255,59,48,0.25);
        }

        .bb-news-card.bb-impact-high .bb-news-title {
            color: #ff6b5f;
            font-weight: 800;
        }

        .bb-news-card.bb-impact-medium .bb-news-title {
            color: #ffb24a;
        }

        .bb-news-icon {
            width: 28px;
            height: 28px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-top: 4px;
            background: #18222d;
            border: 3px solid #36d5f5;
            color: #d8f8ff;
            font-size: 0.62rem;
            font-weight: 900;
            letter-spacing: 0.2px;
        }

        .bb-news-title {
            color: #edf2f7;
            font-size: 0.95rem;
            font-weight: 700;
            line-height: 1.3;
            margin-bottom: 3px;
        }

        .bb-news-card:not(.bb-featured) .bb-news-title {
            font-weight: 500;
        }

        .bb-news-summary {
            color: #d1d8e0;
            font-size: 0.88rem;
            line-height: 1.42;
            margin-top: 4px;
        }

        .bb-news-card:not(.bb-featured) .bb-news-summary {
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            overflow: hidden;
        }

        .bb-news-meta {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 6px;
            margin-top: 6px;
            color: #9aa6b2;
            font-size: 0.76rem;
            line-height: 1.25;
        }

        .bb-news-age {
            color: #cbd5e1;
            font-weight: 700;
        }

        .bb-news-tag {
            display: inline-flex;
            align-items: center;
            border-radius: 4px;
            padding: 1px 6px;
            background: #303946;
            color: #b7c0ca;
            font-size: 0.7rem;
            line-height: 1.45;
        }

        .bb-impact-badge {
            display: inline-flex;
            align-items: center;
            border-radius: 4px;
            padding: 1px 6px;
            font-size: 0.68rem;
            line-height: 1.45;
            font-weight: 900;
            letter-spacing: 0.3px;
        }

        .bb-impact-badge.high {
            background: #4a1111;
            color: #ff6b5f;
            border: 1px solid rgba(255,59,48,0.35);
        }

        .bb-impact-badge.critical {
            background: #ff2d20;
            color: #fff;
            border: 1px solid rgba(255,255,255,0.28);
            box-shadow: 0 0 14px rgba(255,59,48,0.22);
        }

        .bb-impact-badge.medium {
            background: #3d2804;
            color: #ffb24a;
            border: 1px solid rgba(255,153,0,0.35);
        }

        .bb-impact-badge.low {
            background: #1f2937;
            color: #94a3b8;
            border: 1px solid rgba(148,163,184,0.18);
        }

        .bb-news-link {
            color: #aeb8c4 !important;
            text-decoration: none !important;
            align-self: end;
            justify-self: center;
            font-size: 0.9rem;
            opacity: 0.85;
        }

        .bb-news-link:hover {
            color: #36d5f5 !important;
            opacity: 1;
        }

        .bb-news-close {
            position: absolute;
            top: 4px;
            right: 6px;
            color: #bac4ce;
            font-size: 1.2rem;
            font-weight: 800;
            line-height: 1;
        }
        
        .bb-status-footer {
            background-color: #050505;
            border: 1px solid #222222;
            padding: 0.4rem 1rem;
            border-radius: 4px;
            font-family: 'Consolas', monospace;
            font-size: 0.75rem;
            color: #6b7280;
            margin-top: 15px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        @media (max-width: 900px) {
            .bb-quote-card-grid {
                grid-template-columns: repeat(3, minmax(98px, 1fr));
            }
            .bb-status-footer {
                display: block;
            }
        }

        @media (max-width: 640px) {
            .bb-quote-card-grid {
                grid-template-columns: repeat(2, minmax(0, 1fr));
            }
            .bb-quote-tabs {
                overflow-x: auto;
                padding-bottom: 4px;
            }
        }
        
        .bb-status-led {
            display: inline-block;
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background-color: #00FFA3;
            box-shadow: 0 0 6px #00FFA3;
            margin-right: 5px;
            animation: bb-led-pulse 1.2s infinite;
        }
        
        @keyframes bb-led-pulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.3; }
        }
    </style>
    """, unsafe_allow_html=True)

    global_data = get_global_markets_data()

    def render_quote_grids(data):
        if not data:
            st.info("Aguardando grades de cotacoes globais.")
            return

        categories = data.get("categories", data)
        preferred_order = [
            "📊 ÍNDICES",
            "💱 MOEDAS / FOREX",
            "🇺🇸 ETFs SETORIAIS",
            "🌏 EMERGENTES & BRASIL",
            "🇺🇸 TREASURIES (YIELDS)",
            "🛢️ COMMODITIES & CRIPTO",
        ]

        def find_category(name):
            if name in categories:
                return categories.get(name)
            normalized = name.split(" ", 1)[-1].lower()
            for key, value in categories.items():
                if str(key).split(" ", 1)[-1].lower() == normalized:
                    return value
            return None

        def fmt_num(value):
            try:
                value_float = float(value)
                if abs(value_float) >= 10:
                    return f"{value_float:.2f}"
                return f"{value_float:.4f}"
            except Exception:
                return "---"

        def assets_from(category_name):
            assets = find_category(category_name)
            return assets if isinstance(assets, list) else []

        indices_assets = assets_from("📊 ÍNDICES")
        fx_assets = assets_from("💱 MOEDAS / FOREX")
        etf_assets = assets_from("🇺🇸 ETFs SETORIAIS")
        emerg_assets = assets_from("🌏 EMERGENTES & BRASIL")
        bond_assets = assets_from("🇺🇸 TREASURIES (YIELDS)")
        di_assets = assets_from("🇧🇷 DI FUTURO")
        commodity_assets = assets_from("🛢️ COMMODITIES & CRIPTO")

        commodity_names = {str(asset.get("name", "")).upper(): asset for asset in commodity_assets}
        display_groups = [
            ("Indices", indices_assets),
            ("Energy", [commodity_names[name] for name in ["BRENT OIL", "WTI OIL", "NATURAL GAS"] if name in commodity_names]),
            ("Sectors", etf_assets),
            ("Bonds", bond_assets),
            ("DI BR", di_assets),
            ("Metals", [commodity_names[name] for name in ["GOLD", "SILVER", "COPPER", "PLATINUM", "PALLADIUM"] if name in commodity_names]),
            ("Crypto", [commodity_names[name] for name in ["BITCOIN", "ETHEREUM", "SOLANA"] if name in commodity_names]),
            ("Currencies", fx_assets),
            ("Emerg", emerg_assets),
        ]

        panels = []
        tabs = ["All", "Indices", "Energy", "Bonds", "DI BR", "Sectors", "Metals", "Crypto", "Currencies"]
        for category_name, assets in display_groups:
            if not assets:
                continue
            cards = []
            for asset in assets:
                name = esc(asset.get("name", "---"))
                price = fmt_num(asset.get("price"))
                freshness_label, freshness_state = quote_freshness_label(asset)
                freshness_class = " stale" if freshness_state == "stale" else " unknown-time" if freshness_state == "unknown" else ""
                try:
                    change_value = float(asset.get("change", 0))
                    change = f"{change_value:+.2f}%"
                    change_class = "up" if change_value > 0 else "down" if change_value < 0 else "flat"
                except Exception:
                    change = "---"
                    change_class = "flat"
                high = fmt_num(asset.get("high", asset.get("price")))
                low = fmt_num(asset.get("low", asset.get("price")))
                cards.append(
                    f"<article class='bb-quote-card {change_class}{freshness_class}'>"
                    f"<div class='bb-quote-symbol'>{name}</div>"
                    f"<div class='bb-quote-freshness' title='{esc(freshness_label)}'>{esc(freshness_label)}</div>"
                    f"<div class='bb-quote-price'>{price}</div>"
                    f"<div class='bb-quote-range'>"
                    f"<div><div>H {high}</div><div class='bb-quote-low'>L {low}</div></div>"
                    f"<div class='bb-quote-change'>{change}</div>"
                    f"</div>"
                    f"</article>"
                )

            panels.append(
                f"<section class='bb-quote-panel'>"
                f"<h3 class='bb-quote-title'>{esc(category_name)}</h3>"
                f"<div class='bb-quote-card-grid'>{''.join(cards)}</div>"
                f"</section>"
            )

        if panels:
            tab_html = "".join(
                f"<span class='bb-quote-tab {'active' if tab == 'All' else 'muted'}'>{tab}</span>"
                for tab in tabs
            )
            st.markdown(f"<div class='bb-quote-tabs'>{tab_html}</div><div class='bb-quote-grid'>{''.join(panels)}</div>", unsafe_allow_html=True)

    render_bloomberg_news_feed_fragment()
    render_quote_grids(global_data)
    return

    st.caption("Atualizacao automatica reduzida para 60s para manter a pagina responsiva. Use o filtro para focar nas manchetes relevantes.")
    if st.button("Atualizar feed agora", use_container_width=True, key="bb_refresh_news"):
        load_bloomberg_news_feed.clear()
    filter_term = st.text_input(
        "Filtrar noticias",
        placeholder="Digite Fed, dolar, petroleo, Brasil...",
        label_visibility="collapsed",
        key="bb_news_filter",
    ).strip()

    news_list, news_sources, news_warnings, feed_loaded_at = load_bloomberg_news_feed(0)
    for warning in news_warnings[:2]:
        st.warning(warning)

    if not news_list:
        st.info("Carregando noticias novas. Assim que houver historico, as ultimas 10 permanecem visiveis aqui.")
        return

    # Filtra notícias se houver termo ativo
    if filter_term:
        filtered_news = [
            item for item in news_list
            if filter_term.lower() in news_title(item).lower()
            or filter_term.lower() in news_summary(item).lower()
        ]
    else:
        filtered_news = news_list

    impact_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    filtered_news = sorted(
        filtered_news,
        key=lambda item: (
            impact_order.get(market_impact(item)[0], 9),
            -(item.get("timestamp") or 0),
        ),
    )

    critical_count = sum(1 for item in filtered_news if market_impact(item)[0] == "critical")
    high_count = sum(1 for item in filtered_news if market_impact(item)[0] == "high")
    medium_count = sum(1 for item in filtered_news if market_impact(item)[0] == "medium")
    latest_time = esc(filtered_news[0].get("published_str", "--:--")) if filtered_news else "--:--"
    st.markdown(
        f'<div class="bb-news-toolbar">'
        f'<div class="bb-news-stat"><span>Noticias</span><strong>{len(filtered_news)}</strong></div>'
        f'<div class="bb-news-stat"><span>Urgente</span><strong style="color:#ff2d20;">{critical_count}</strong></div>'
        f'<div class="bb-news-stat"><span>Alto impacto</span><strong style="color:#ff6b5f;">{high_count}</strong></div>'
        f'<div class="bb-news-stat"><span>Impacto medio</span><strong style="color:#ffb24a;">{medium_count}</strong></div>'
        f'<div class="bb-news-stat"><span>Mais recente</span><strong>{latest_time}</strong></div>'
        f'</div>',
        unsafe_allow_html=True,
    )

    # Notícia ativa
    if "selected_news_id" not in st.session_state:
        st.session_state.selected_news_id = None
    if not st.session_state.selected_news_id and filtered_news:
        st.session_state.selected_news_id = filtered_news[0]["id"]

    # 3. Feed de Notícias fixo
    if filtered_news:
        cards = []
        for idx, item in enumerate(filtered_news[:45]):
            is_featured = item.get("id") == st.session_state.selected_news_id or idx == 0
            impact_level, impact_label, impact_reasons = market_impact(item)
            title = esc(news_title(item))
            summary_raw = news_summary(item)
            summary = esc(summary_raw)
            published = esc(item.get("published_str", "00:00"))
            source = esc(item.get("source", "Financial Juice"))
            link = safe_external_url(item.get("link"))
            icon_text = esc("FJ" if source == "Financial Juice" else source[:2].upper())
            tags_html = "".join(f'<span class="bb-news-tag">{esc(tag)}</span>' for tag in infer_tags(item))
            impact_badge = (
                f'<span class="bb-impact-badge {impact_level}">{esc(impact_label)}</span>'
                if impact_label
                else ""
            )
            reason_tags = "".join(f'<span class="bb-news-tag">{esc(reason)}</span>' for reason in impact_reasons)
            featured_class = " bb-featured" if is_featured else ""
            impact_class = f" bb-impact-{impact_level}" if impact_level in ["critical", "high", "medium"] else ""
            close_html = '<span class="bb-news-close">×</span>' if is_featured else ""
            summary_html = (
                f'<div class="bb-news-summary">{summary}</div>'
                if summary and summary != title
                else ""
            )

            cards.append(
                f'<div class="bb-news-card{featured_class}{impact_class}">'
                f'{close_html}'
                f'<div class="bb-news-rail"></div>'
                f'<div class="bb-news-icon">{icon_text}</div>'
                f'<div class="bb-news-content">'
                f'<div class="bb-news-title">{title}</div>'
                f'{summary_html}'
                f'<div class="bb-news-meta">'
                f'<span>{published}</span><span>{source}</span>{impact_badge}{reason_tags}{tags_html}'
                f'</div>'
                f'</div>'
                f'<a class="bb-news-link" href="{link}" target="_blank" rel="noopener noreferrer">↗</a>'
                f'</div>'
            )
        feed_header = (
            f'<div class="bb-feed-header">'
            f'<span>Feed de Noticias em Tempo Real</span>'
            f'<span class="bb-live-pill"><span class="bb-status-led"></span>LIVE • {esc(" + ".join(news_sources) or "Fontes")} • {len(filtered_news)} noticias</span>'
            f'</div>'
        )
        st.markdown(f'<div class="bb-news-feed">{feed_header}{"".join(cards)}</div>', unsafe_allow_html=True)
    else:
        st.info("Nenhuma manchete correspondente encontrada.")

    # 4. Status Bar inferior
    st.markdown(f"""
    <div class="bb-status-footer">
        <div>
            <span class="bb-status-led"></span>
            <span style="color: #00FFA3; font-weight: bold;">LIVE FEED</span>
            &nbsp;|&nbsp; Feed em ingles, sem traducao, atualiza a cada 30s
            &nbsp;|&nbsp; Origem: {esc(" + ".join(news_sources) or "Fontes")}
        </div>
        <div>
            Ultimo Refresh: {feed_loaded_at}
            &nbsp;|&nbsp; Fonte critica: Financial Juice RSS + cache Supabase
        </div>
    </div>
    """, unsafe_allow_html=True)

def render_terminal_global_correlation_panel():
    interval = "1"
    st.markdown(
        """
        <div style="border:1px solid #243244; border-radius:8px 8px 0 0; padding:10px 12px; background:#0b1220;">
            <div style="font-size:0.72rem; color:#94A3B8; font-weight:900; text-transform:uppercase;">Correlação Macro</div>
            <div style="font-size:0.82rem; color:#E5E7EB; font-weight:800; margin-top:2px;">USA500 | GOLD | UKOIL | US02Y | US10Y | US30Y | DXY</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    tv_html = f"""
    <div class="tradingview-widget-container" style="height: 1085px; width: 100%; background:#0b0f17;">
      <div id="tg_side_correlation_tv" style="height: 100%; width: 100%;"></div>
      <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
      <script type="text/javascript">
      new TradingView.widget(
      {{
        "autosize": true,
        "symbol": "USA500",
        "interval": "{interval}",
        "timezone": "America/Sao_Paulo",
        "theme": "dark",
        "style": "2",
        "locale": "br",
        "toolbar_bg": "#0b0f17",
        "enable_publishing": false,
        "hide_top_toolbar": false,
        "hide_side_toolbar": true,
        "allow_symbol_change": true,
        "save_image": false,
        "details": false,
        "hotlist": false,
        "calendar": false,
        "hide_volume": true,
        "container_id": "tg_side_correlation_tv",
        "overrides": {{
            "mainSeriesProperties.lineStyle.color": "#B026FF",
            "mainSeriesProperties.lineStyle.linewidth": 3,
            "paneProperties.background": "#0b0f17",
            "paneProperties.vertGridProperties.color": "#1f2937",
            "paneProperties.horzGridProperties.color": "#1f2937"
        }},
        "studies": [
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "TVC:GOLD" }}, "plots": {{ "Plot": {{ "color": "#FFD166" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "TVC:UKOIL" }}, "plots": {{ "Plot": {{ "color": "#2F80ED" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "OTCB:US02Y" }}, "plots": {{ "Plot": {{ "color": "#FACC15" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "OTCB:US10Y" }}, "plots": {{ "Plot": {{ "color": "#FF9800" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "OTCB:US30Y" }}, "plots": {{ "Plot": {{ "color": "#00BFFF" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "CAPITALCOM:DXY" }}, "plots": {{ "Plot": {{ "color": "#F8FAFC" }} }} }}
        ]
      }}
      );
      </script>
    </div>
    """
    components.html(tv_html, height=1100)


def render_terminal_global_layout_css():
    st.markdown(
        """
        <style>
        div[data-testid="stMainBlockContainer"] {
            max-width: 98vw;
            padding-left: 1.25rem;
            padding-right: 1.25rem;
        }
        .tg-full-divider {
            width: calc(98vw - 2.5rem);
            border-top: 1px solid #263244;
            margin: 38px 0 26px 0;
        }
        div[data-testid="column"]:has(#tg-side-correlation-anchor) {
            position: sticky;
            top: 0.75rem;
            align-self: flex-start;
        }
        @media (max-width: 1100px) {
            div[data-testid="column"]:has(#tg-side-correlation-anchor) {
                display: none;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_terminal_global_macro_class_comparatives():
    """Render compact macro class comparison charts below Terminal Global charts."""
    def render_macro_class_chart(title, description, container_id, main_symbol, main_color, overlays):
        chart_height = 940
        interval = "5"
        studies = ",\n          ".join(
            [
                '{{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "{}" }}, "plots": {{ "Plot": {{ "color": "{}" }} }} }}'.format(symbol, color)
                for symbol, color, _label in overlays
            ]
        )
        legend_items = "".join(
            [
                f"<span style='display:inline-flex; align-items:center; gap:5px; margin-right:9px; margin-bottom:5px; color:#CBD5E1; font-size:0.68rem; font-weight:800;'><i style='width:8px; height:8px; border-radius:50%; background:{color}; display:inline-block;'></i>{label}</span>"
                for _symbol, color, label in [(main_symbol, main_color, "Base")] + overlays
            ]
        )
        st.markdown(f"#### {title}")
        st.markdown(
            f"<div style='color:#94A3B8; font-size:0.76rem; line-height:1.25; min-height:34px; margin-bottom:7px;'>{description}</div>"
            f"<div style='margin-bottom:8px;'>{legend_items}</div>",
            unsafe_allow_html=True,
        )
        tv_html_class = f"""
        <div class="tradingview-widget-container" style="height: {chart_height}px; width: 100%; background:#0b0f17;">
          <div id="{container_id}" style="height: 100%; width: 100%;"></div>
          <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
          <script type="text/javascript">
          new TradingView.widget(
          {{
            "autosize": true,
            "symbol": "{main_symbol}",
            "interval": "{interval}",
            "timezone": "America/Sao_Paulo",
            "theme": "dark",
            "style": "2",
            "locale": "br",
            "toolbar_bg": "#0b0f17",
            "enable_publishing": false,
            "hide_top_toolbar": false,
            "hide_side_toolbar": true,
            "allow_symbol_change": true,
            "save_image": true,
            "details": false,
            "hotlist": false,
            "calendar": false,
            "hide_volume": true,
            "container_id": "{container_id}",
            "overrides": {{
                "mainSeriesProperties.lineStyle.color": "{main_color}",
                "mainSeriesProperties.lineStyle.linewidth": 3,
                "scalesProperties.scaleMode": 2,
                "paneProperties.background": "#0b0f17",
                "paneProperties.vertGridProperties.color": "#1f2937",
                "paneProperties.horzGridProperties.color": "#1f2937"
            }},
            "studies": [
              {studies}
            ]
          }}
          );
          </script>
        </div>
        """
        components.html(tv_html_class, height=chart_height + 20)

    st.markdown("<div class='tg-full-divider'></div>", unsafe_allow_html=True)
    st.markdown("### Comparativo por Classe Macro")
    st.markdown(
        "<p style='color:#94A3B8; font-size:0.88rem; margin-top:-4px;'>Leituras em 5 minutos: commodities, moedas, equity e bonds.</p>",
        unsafe_allow_html=True,
    )
    commodity_col, fx_col, equity_col, bonds_col = st.columns(4, gap="small")
    with commodity_col:
        render_macro_class_chart(
            "Commodities",
            "Energia, metais industriais e metais preciosos pela fonte ActivTrades.",
            "tg_macro_commodities",
            "ACTIVTRADES:BRENT",
            "#22C55E",
            [
                ("ACTIVTRADES:LCRUDE", "#F97316", "Petroleo WTI"),
                ("ACTIVTRADES:NGAS", "#60A5FA", "Gas natural"),
                ("ACTIVTRADES:COPPERN2026", "#D97706", "Cobre"),
                ("ACTIVTRADES:GOLD", "#FACC15", "Ouro"),
                ("ACTIVTRADES:SILVER", "#E2E8F0", "Prata"),
            ],
        )
    with fx_col:
        render_macro_class_chart(
            "FX",
            "Moedas de commodities, safe havens/majors, emergentes e carry.",
            "tg_macro_fx",
            "CAPITALCOM:DXY",
            "#F8FAFC",
            [
                ("OANDA:AUDUSD", "#22C55E", "AUDUSD"),
                ("OANDA:USDCAD", "#F97316", "USDCAD"),
                ("OANDA:GBPUSD", "#A855F7", "GBPUSD"),
                ("OANDA:EURUSD", "#38BDF8", "EURUSD"),
                ("FX_IDC:BRLUSD", "#FACC15", "BRLUSD"),
                ("OANDA:USDJPY", "#EF4444", "USDJPY"),
            ],
        )
    with equity_col:
        render_macro_class_chart(
            "Equity",
            "Indices globais: volatilidade, EUA, Brasil, Europa e Japao.",
            "tg_macro_equity",
            "ACTIVTRADES:USA500",
            "#A855F7",
            [
                ("ACTIVTRADES:VXX.US", "#EF4444", "VIX/VXX"),
                ("ACTIVTRADES:JP225", "#38BDF8", "Nikkei"),
                ("ACTIVTRADES:BRA50", "#22C55E", "IBOV/BRA50"),
                ("ACTIVTRADES:EURO50", "#F97316", "EuroStoxx"),
                ("ACTIVTRADES:USARUS", "#FACC15", "RTY/Russell"),
                ("ACTIVTRADES:USATEC", "#60A5FA", "Nasdaq"),
            ],
        )
    with bonds_col:
        render_macro_class_chart(
            "Bonds",
            "Curvas globais: EUA.",
            "tg_macro_bonds",
            "OTCB:US10Y",
            "#FF9800",
            [
                ("OTCB:US02Y", "#FACC15", "2Y USA"),
                ("OTCB:US30Y", "#00BFFF", "30Y USA"),
            ],
        )
def _momentum_score_color(score: float) -> str:
    if score >= 70:
        return "#00FFA3"
    if score >= 40:
        return "#22C55E"
    if score >= 15:
        return "#84CC16"
    if score <= -70:
        return "#FF2D2D"
    if score <= -40:
        return "#EF4444"
    if score <= -15:
        return "#FB7185"
    return "#94A3B8"


def _render_momentum_rank(items: list[dict[str, Any]], title: str, side: str, mode: str = "daily") -> str:
    esc = html.escape
    rows = []
    for item in items[:8]:
        score = float(item.get("adjusted_score") or 0)
        color = _momentum_score_color(score)
        sign = "+" if score > 0 else ""
        if mode == "intraday":
            metrics = f"15m {float(item.get('mom15') or 0):+.2f}% | 30m {float(item.get('mom30') or 0):+.2f}% | Dia {float(item.get('day_mom') or 0):+.2f}%"
        else:
            metrics = f"M21 {float(item.get('mom21') or 0):+.1f}% | M63 {float(item.get('mom63') or 0):+.1f}%"
        rows.append(textwrap.dedent(f"""
        <div class="gm-row">
            <div>
                <strong>{esc(str(item.get('symbol', '---')))}</strong>
                <span>{esc(str(item.get('asset_class', '---')))} | {esc(str(item.get('regime', '---')))}</span>
            </div>
            <div class="gm-metrics">
                <b style="color:{color};">{sign}{score:.1f}</b>
                <small>{esc(metrics)}</small>
            </div>
        </div>
        """).strip())
    if not rows:
        rows.append("<div class='gm-empty'>Sem ativos suficientes agora.</div>")
    accent = "#00FFA3" if side == "buy" else "#FF4B4B"
    return textwrap.dedent(f"""
    <section class="gm-panel" style="border-top-color:{accent};">
        <div class="gm-panel-title">{esc(title)}</div>
        {''.join(rows)}
    </section>
    """).strip()


def _render_extended_momentum_radar(rows: list[dict]) -> None:
    if not rows:
        return
    session_label = "PRE" if rows[0].get("session") == "PRE" else "POS"
    st.markdown(f"##### Radar {session_label}-market")
    st.caption("Movimentos contra o fechamento regular; nao alteram o score intradiario.")
    columns = st.columns(min(6, len(rows)))
    for column, item in zip(columns, rows[:6]):
        value = float(item.get("change") or 0)
        label = f"{item.get('symbol', '---')}{' | GAP' if item.get('alert') else ''}"
        with column:
            st.metric(label, f"{float(item.get('price') or 0):.2f}", f"{value:+.2f}%")


def render_global_momentum_screener():
    """Compact cross-asset momentum monitor for Terminal Global."""
    try:
        from execution.global_momentum_screener import (
            CACHE_TTL_SECONDS,
            INTRADAY_CACHE_TTL_SECONDS,
            build_global_momentum_screener,
            build_intraday_momentum_screener,
            load_cached_global_momentum,
            load_cached_intraday_momentum,
        )
    except Exception as exc:
        st.info(f"Momentum Screener indisponivel: {exc}")
        return

    st.markdown("""
    <style>
        .gm-wrap { background:#07111f; border:1px solid #1f334a; border-radius:8px; padding:14px; margin:14px 0 18px; }
        .gm-head { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-bottom:12px; }
        .gm-title { color:#E5F0FF; font-size:1.05rem; font-weight:950; margin:0; }
        .gm-sub { color:#8BA4C2; font-size:.76rem; margin-top:3px; font-family:"Roboto Mono", Consolas, monospace; }
        .gm-kpis { display:grid; grid-template-columns:repeat(4, minmax(120px, 1fr)); gap:8px; margin:10px 0 12px; }
        .gm-kpi { background:#0B1627; border:1px solid #203650; border-radius:7px; padding:9px 10px; }
        .gm-kpi span { display:block; color:#8BA4C2; font-size:.66rem; font-weight:900; text-transform:uppercase; letter-spacing:.05em; }
        .gm-kpi strong { display:block; color:#F8FAFC; font-size:1rem; margin-top:3px; }
        .gm-grid { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
        .gm-panel { background:#08111D; border:1px solid #1F2F46; border-top:3px solid #334155; border-radius:8px; padding:10px; }
        .gm-panel-title { color:#BBD7FF; font-size:.72rem; font-weight:950; text-transform:uppercase; letter-spacing:.05em; margin-bottom:8px; }
        .gm-row { display:flex; justify-content:space-between; gap:10px; border-top:1px solid rgba(148,163,184,.14); padding:8px 0; }
        .gm-row:first-of-type { border-top:0; }
        .gm-row strong { color:#F8FAFC; font-size:.86rem; }
        .gm-row span { display:block; color:#8BA4C2; font-size:.68rem; margin-top:2px; }
        .gm-metrics { text-align:right; min-width:128px; }
        .gm-metrics b { display:block; font-size:.9rem; }
        .gm-metrics small { display:block; color:#9CA3AF; font-size:.66rem; margin-top:2px; }
        .gm-class-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(135px, 1fr)); gap:7px; margin-top:10px; }
        .gm-class { background:#0B1627; border:1px solid #203650; border-radius:7px; padding:8px; }
        .gm-class b { color:#F8FAFC; font-size:.78rem; }
        .gm-class span { display:block; color:#8BA4C2; font-size:.66rem; margin-top:3px; }
        .gm-empty { color:#38BDF8; background:#0B223A; border-radius:7px; padding:10px; font-size:.8rem; }
        @media (max-width: 900px) { .gm-kpis, .gm-grid { grid-template-columns:1fr; } }
    </style>
    """, unsafe_allow_html=True)

    col_title, col_mode, col_button = st.columns([0.58, 0.20, 0.22])
    with col_title:
        st.markdown("#### TTS Global Momentum Screener")
        st.caption("Snapshot quantitativo leve: momentum estrutural e fluxo intradiario por classe.")
    with col_mode:
        mode = st.radio(
            "Modo",
            ["Intraday", "Diario"],
            horizontal=True,
            label_visibility="collapsed",
            key="global_momentum_mode",
        )
    with col_button:
        refresh_label = "Atualizar Intraday" if mode == "Intraday" else "Atualizar Diario"
        refresh = st.button(refresh_label, use_container_width=True, key=f"global_momentum_refresh_{mode.lower()}")

    payload = None
    is_intraday = mode == "Intraday"
    if refresh:
        spinner_label = "Calculando fluxo intradiario..." if is_intraday else "Calculando momentum global..."
        with st.spinner(spinner_label):
            try:
                payload = build_intraday_momentum_screener(force_refresh=True) if is_intraday else build_global_momentum_screener(force_refresh=True)
            except Exception as exc:
                st.warning(f"Falha ao atualizar Momentum Screener: {exc}")
                payload = (load_cached_intraday_momentum if is_intraday else load_cached_global_momentum)(max_age_seconds=7 * 24 * 3600)
    else:
        payload = load_cached_intraday_momentum(max_age_seconds=INTRADAY_CACHE_TTL_SECONDS) if is_intraday else load_cached_global_momentum(max_age_seconds=CACHE_TTL_SECONDS)
        if payload is None:
            payload = (load_cached_intraday_momentum if is_intraday else load_cached_global_momentum)(max_age_seconds=7 * 24 * 3600)

    extended_rows = _extended_market_rows(get_global_markets_data()) if is_intraday else []
    _render_extended_momentum_radar(extended_rows)

    if not payload:
        st.info(f"Momentum Screener {mode} aguardando primeiro ciclo. Clique em {refresh_label} para gerar o snapshot.")
        return

    esc = html.escape
    age_min = max(0, int((time.time() - float(payload.get("generated_ts", time.time()))) / 60))
    classes = payload.get("class_summary", [])
    top_class = classes[0].get("asset_class", "---") if classes else "---"
    weak_class = classes[-1].get("asset_class", "---") if classes else "---"
    regime = str(payload.get("global_regime", "---"))
    regime_color = "#00FFA3" if ("Risk-on" in regime or "comprador" in regime.lower()) else "#FF4B4B" if ("Risk-off" in regime or "vendedor" in regime.lower()) else "#F59E0B"

    class_cards = []
    for item in classes[:10]:
        score = float(item.get("median_score") or 0)
        class_cards.append(textwrap.dedent(f"""
        <div class="gm-class">
            <b>{esc(str(item.get('asset_class', '---')))}</b>
            <span style="color:{_momentum_score_color(score)};">Score mediano {score:+.1f}</span>
            <span>{esc(str(item.get('regime', '---')))} | {int(item.get('count') or 0)} ativos</span>
        </div>
        """).strip())

    html_block = textwrap.dedent(f"""
    <div class="gm-wrap">
        <div class="gm-head">
            <div>
                    <div class="gm-title">{"Fluxo Intradiario Global" if is_intraday else "Regime de Momentum Global"}</div>
                    <div class="gm-sub">Atualizado: {esc(str(payload.get('generated_at', '---')))} | cache {age_min} min | {int(payload.get('assets_loaded') or 0)} ativos</div>
            </div>
            <div style="color:{regime_color}; font-size:1.15rem; font-weight:950;">{esc(regime)}</div>
        </div>
        <div class="gm-kpis">
            <div class="gm-kpi"><span>Classe lider</span><strong>{esc(str(top_class))}</strong></div>
            <div class="gm-kpi"><span>Classe fraca</span><strong>{esc(str(weak_class))}</strong></div>
            <div class="gm-kpi"><span>Score mediano</span><strong>{float(payload.get('median_score') or 0):+.1f}</strong></div>
            <div class="gm-kpi"><span>Comprador / Vendedor</span><strong>{float(payload.get('pct_positive') or 0):.0f}% / {float(payload.get('pct_negative') or 0):.0f}%</strong></div>
        </div>
            <div class="gm-grid">
                {_render_momentum_rank(payload.get('top_buy', []), 'Top Fluxo Comprador' if is_intraday else 'Top Momentum Comprador', 'buy', 'intraday' if is_intraday else 'daily')}
                {_render_momentum_rank(payload.get('top_sell', []), 'Top Fluxo Vendedor' if is_intraday else 'Top Momentum Vendedor', 'sell', 'intraday' if is_intraday else 'daily')}
            </div>
        <div class="gm-class-grid">{''.join(class_cards)}</div>
    </div>
    """).strip()
    st.markdown(html_block, unsafe_allow_html=True)

def _macro_block_color(score: float) -> str:
    try:
        value = float(score)
    except Exception:
        value = 0.0
    if value >= 0.45:
        return "#FF4B4B"
    if value <= -0.45:
        return "#00FFA3"
    return "#FFB020"


def pagina_monitor_macro():
    """Monitor macro quantitativo baseado em FRED e calendario economico."""
    st.title("MONITOR MACRO")
    st.caption("Motor deterministico: FRED estrutural + surpresa dos eventos USD/BRL da semana.")
    render_live_market_context("Contexto global ao vivo", (
        ("DXY", ("DX-Y.NYB", "DXY (Dólar Index)"), "price"),
        ("S&P 500", ("^GSPC", "S&P 500"), "price"),
        ("VIX", ("^VIX", "VIX"), "price"),
        ("Treasury 10Y", ("^TNX", "US 10Y (Yield)", "US10Y"), "yield"),
    ))

    try:
        from execution.macro_fred_monitor import build_macro_fred_monitor, load_cached_macro_fred_monitor, load_macro_history
    except Exception as e:
        st.error(f"Monitor Macro indisponivel: {e}")
        return

    refresh = st.button("Atualizar Monitor Macro", type="primary", use_container_width=True, key="macro_monitor_refresh")

    try:
        if refresh:
            calendar_events = get_calendar_data() or []
            with st.spinner("Atualizando FRED e interpretando eventos da semana..."):
                payload = build_macro_fred_monitor(calendar_events=calendar_events, force_refresh=True)
        else:
            # A pagina precisa abrir instantaneamente: FRED/calendario so rodam no botao.
            payload = load_cached_macro_fred_monitor(max_age_seconds=30 * 24 * 60 * 60)
    except Exception as e:
        st.error(f"Erro ao atualizar Monitor Macro: {e}")
        return

    if not payload:
        st.info("Monitor Macro sem cache local ainda. Clique em Atualizar Monitor Macro para gerar a primeira leitura.")
        return

    try:
        updated_dt = datetime.fromisoformat(str(payload.get("updated_at", "")).replace("Z", "+00:00"))
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        age_minutes = (datetime.now(ZoneInfo("America/Sao_Paulo")) - updated_dt.astimezone(ZoneInfo("America/Sao_Paulo"))).total_seconds() / 60
        if age_minutes > 360:
            st.warning(f"Exibindo cache do Monitor Macro ({age_minutes/60:.1f}h). Use Atualizar Monitor Macro para recalcular FRED e eventos.")
    except Exception:
        pass

    regime = payload.get("regime", {}) if isinstance(payload, dict) else {}
    blocks = payload.get("blocks", {}) if isinstance(payload, dict) else {}
    series = payload.get("series", []) if isinstance(payload, dict) else []
    events = payload.get("events", []) if isinstance(payload, dict) else []
    top_events = payload.get("top_events", []) if isinstance(payload, dict) else []
    top_series = payload.get("top_series", []) if isinstance(payload, dict) else []
    weekly_narrative = payload.get("weekly_narrative", {}) if isinstance(payload, dict) else {}

    regime_name = html.escape(str(regime.get("regime", "---")))
    fed_bias = html.escape(str(regime.get("fed_bias", "---")))
    risk_bias = html.escape(str(regime.get("risk_bias", "---")))
    confidence = html.escape(str(regime.get("confidence", "---")))
    macro_score = float(regime.get("macro_score") or 0)
    score_color = _macro_block_color(macro_score)
    updated_at = html.escape(str(payload.get("updated_at", "---")).replace("T", " "))
    summary = html.escape(str(regime.get("summary", "Sem resumo macro.")))

    with st.expander("CME FedWatch · probabilidades para as próximas reuniões do FOMC", expanded=False):
        st.caption(
            "Probabilidades implícitas nos futuros de Fed Funds de 30 dias, exibidas pelo componente oficial da CME. "
            "São expectativas de mercado, não uma previsão garantida nem recomendação."
        )
        st.link_button(
            "Abrir FedWatch no site da CME",
            "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool",
        )
        st.info(
            "A CME valida a origem da sessão e bloqueia o FedWatch quando o QuikStrike é aberto dentro deste dashboard. "
            "Use o botão acima para carregar a ferramenta oficial; as probabilidades continuam atribuídas à CME."
        )

    st.markdown(
        textwrap.dedent(f"""
        <style>
        .macro-monitor-hero {{
            border:1px solid #23324A; background:linear-gradient(135deg,#08111F,#0D1B2E);
            border-radius:10px; padding:18px 20px; margin:10px 0 14px;
            box-shadow:0 0 0 1px rgba(56,189,248,.08) inset;
        }}
        .macro-monitor-grid {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px;}}
        .macro-monitor-kpi {{
            border:1px solid #263244; background:#0B1220; border-radius:8px; padding:12px;
            min-height:82px;
        }}
        .macro-monitor-kpi span, .macro-block span {{display:block; color:#8AA0BF; font-size:.70rem; font-weight:900; text-transform:uppercase; letter-spacing:.05em;}}
        .macro-monitor-kpi strong {{display:block; color:#F8FAFC; font-size:1.35rem; margin-top:5px;}}
        .macro-monitor-blocks {{display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; margin:12px 0;}}
        .macro-block {{border:1px solid #263244; background:#0B1220; border-radius:8px; padding:12px; min-height:174px;}}
        .macro-block strong {{display:block; color:#F8FAFC; font-size:1rem; margin:5px 0;}}
        .macro-split {{display:grid; grid-template-columns:1fr 1fr; gap:6px; margin:8px 0;}}
        .macro-mini {{border:1px solid #1E293B; background:#08111F; border-radius:6px; padding:7px;}}
        .macro-mini b {{display:block; color:#F8FAFC; font-size:.86rem; margin-top:2px;}}
        .macro-driver {{color:#B7C4D7; font-size:.78rem; line-height:1.35; margin-top:4px;}}
        .macro-narrative {{border:1px solid #263244; background:#08111F; border-radius:8px; padding:12px 14px; margin:12px 0;}}
        .macro-narrative-title {{color:#BBD7FF; font-size:.72rem; font-weight:950; text-transform:uppercase; letter-spacing:.05em; margin-bottom:8px;}}
        .macro-narrative-grid {{display:grid; grid-template-columns:1.2fr .8fr; gap:14px;}}
        .macro-narrative li {{color:#CBD5E1; font-size:.84rem; margin:4px 0;}}
        .macro-history {{display:flex; gap:8px; overflow-x:auto; padding:4px 0 10px; margin:8px 0 12px;}}
        .macro-history-card {{min-width:170px; border:1px solid #263244; background:#08111F; border-radius:8px; padding:9px 10px;}}
        .macro-history-card span {{display:block; color:#8AA0BF; font-size:.66rem; font-weight:900; text-transform:uppercase; letter-spacing:.04em;}}
        .macro-history-card strong {{display:block; color:#F8FAFC; font-size:.92rem; margin-top:4px;}}
        .macro-history-card small {{display:block; color:#94A3B8; font-size:.68rem; margin-top:4px;}}
        .macro-events {{border:1px solid #263244; border-radius:8px; overflow:hidden; margin-top:12px;}}
        .macro-event-row {{display:grid; grid-template-columns:90px 70px 1.4fr 110px 1.5fr; gap:10px; padding:10px 12px; border-bottom:1px solid #1E293B; align-items:center; background:#0B1220;}}
        .macro-event-row:nth-child(even) {{background:#08111F;}}
        .macro-badge {{display:inline-block; border-radius:999px; padding:3px 8px; font-size:.68rem; font-weight:900; border:1px solid #334155; color:#CBD5E1;}}
        @media (max-width: 1100px) {{
            .macro-monitor-grid, .macro-monitor-blocks {{grid-template-columns:1fr 1fr;}}
            .macro-narrative-grid {{grid-template-columns:1fr;}}
            .macro-event-row {{grid-template-columns:80px 60px 1fr;}}
            .macro-event-row div:nth-child(4), .macro-event-row div:nth-child(5) {{grid-column:1 / -1;}}
        }}
        </style>
        <div class="macro-monitor-hero">
            <div style="display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap;">
                <div>
                    <div style="color:#8AA0BF; font-size:.72rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase;">Regime macro semanal</div>
                    <div style="color:#F8FAFC; font-size:2.0rem; font-weight:950; margin-top:4px;">{regime_name}</div>
                    <div style="color:#CBD5E1; font-size:.92rem; margin-top:8px; max-width:860px;">{summary}</div>
                </div>
                <div style="text-align:right;">
                    <div style="color:{score_color}; font-size:2.1rem; font-weight:950;">{macro_score:+.2f}</div>
                    <div style="color:#8AA0BF; font-size:.72rem; font-weight:900;">Score macro</div>
                    <div style="color:#64748B; font-size:.68rem; margin-top:8px;">Atualizado {updated_at}</div>
                </div>
            </div>
        </div>
        <div class="macro-monitor-grid">
            <div class="macro-monitor-kpi"><span>Viés Fed</span><strong>{fed_bias}</strong></div>
            <div class="macro-monitor-kpi"><span>Leitura de risco</span><strong>{risk_bias}</strong></div>
            <div class="macro-monitor-kpi"><span>Confiança</span><strong>{confidence}</strong></div>
            <div class="macro-monitor-kpi"><span>Eventos USD/BRL semana</span><strong>{len(events)}</strong></div>
        </div>
        """).strip(),
        unsafe_allow_html=True,
    )

    bullets = weekly_narrative.get("bullets") or []
    conclusion = html.escape(str(weekly_narrative.get("conclusion", "Aguardando leitura semanal.")))
    bullet_html = "".join(f"<li>{html.escape(str(item))}</li>" for item in bullets[:6])
    top_series_html = "".join(
        f"<div class='macro-driver'><b>{html.escape(str(item.get('name', '---')))}</b>: "
        f"{html.escape(str(item.get('reading', '---')))} | score {float(item.get('score') or 0):+.2f}</div>"
        for item in top_series[:5]
    )
    st.markdown(
        textwrap.dedent(f"""
        <div class="macro-narrative">
            <div class="macro-narrative-title">Resumo semanal quantitativo</div>
            <div class="macro-narrative-grid">
                <div>
                    <ul style="margin:0; padding-left:18px;">{bullet_html}</ul>
                    <div style="color:#F8FAFC; font-weight:900; margin-top:10px;">{conclusion}</div>
                </div>
                <div>
                    <div style="color:#8AA0BF; font-size:.70rem; font-weight:900; text-transform:uppercase;">Principais drivers FRED</div>
                    {top_series_html or "<div class='macro-driver'>Sem drivers FRED carregados.</div>"}
                </div>
            </div>
        </div>
        """).strip(),
        unsafe_allow_html=True,
    )

    history = load_macro_history(limit=8)
    if history:
        history_cards = []
        for item in reversed(history):
            h_score = float(item.get("macro_score") or 0)
            h_color = _macro_block_color(h_score)
            h_time = html.escape(str(item.get("updated_at", "---")).replace("T", " ")[:19])
            h_regime = html.escape(str(item.get("regime", "---")))
            h_fed = html.escape(str(item.get("fed_bias", "---")))
            h_risk = html.escape(str(item.get("risk_bias", "---")))
            h_infl = float(item.get("inflation") or 0)
            h_growth = float(item.get("growth") or 0)
            history_cards.append(
                textwrap.dedent(f"""
                <div class="macro-history-card" style="border-top:3px solid {h_color};">
                    <span>{h_time}</span>
                    <strong>{h_regime}</strong>
                    <small>Fed {h_fed} | {h_risk}</small>
                    <small>Score {h_score:+.2f} | Inf {h_infl:+.2f} | Ativ {h_growth:+.2f}</small>
                </div>
                """).strip()
            )
        st.markdown(
            f"""
            <div style="color:#BBD7FF; font-size:.72rem; font-weight:950; text-transform:uppercase; letter-spacing:.05em; margin-top:10px;">Histórico das últimas leituras</div>
            <div class="macro-history">{''.join(history_cards)}</div>
            """,
            unsafe_allow_html=True,
        )

    block_labels = {
        "inflation": "Inflação",
        "labor": "Trabalho",
        "growth": "Atividade",
        "financial_conditions": "Condições financeiras",
        "recession": "Recessão",
    }
    block_html = []
    for key, title in block_labels.items():
        item = blocks.get(key, {}) if isinstance(blocks, dict) else {}
        score = float(item.get("score") or 0)
        structural_score = float(item.get("structural_score") or 0)
        surprise_score = float(item.get("surprise_score") or 0)
        color = _macro_block_color(score)
        structural_color = _macro_block_color(structural_score)
        surprise_color = _macro_block_color(surprise_score)
        drivers = item.get("drivers") or []
        driver_html = "".join(f"<div class='macro-driver'>• {html.escape(str(driver))}</div>" for driver in drivers[:2])
        block_html.append(
            textwrap.dedent(f"""
            <div class="macro-block" style="border-top:3px solid {color};">
                <span>{html.escape(title)}</span>
                <strong>{html.escape(str(item.get('label', 'Neutro')))}</strong>
                <div style="color:{color}; font-size:1.2rem; font-weight:950;">{score:+.2f}</div>
                <div class="macro-split">
                    <div class="macro-mini">
                        <span>FRED</span>
                        <b style="color:{structural_color};">{structural_score:+.2f}</b>
                        <div class="macro-driver">{html.escape(str(item.get('structural_label', 'Estrutural neutro')))}</div>
                    </div>
                    <div class="macro-mini">
                        <span>Semana</span>
                        <b style="color:{surprise_color};">{surprise_score:+.2f}</b>
                        <div class="macro-driver">{html.escape(str(item.get('surprise_label', 'Surpresa neutra')))}</div>
                    </div>
                </div>
                <div class="macro-driver" style="color:#94A3B8;">{html.escape(str(item.get('delta_label', 'sem conflito relevante')))}</div>
                {driver_html or "<div class='macro-driver'>Sem driver suficiente.</div>"}
            </div>
            """).strip()
        )
    st.markdown(f"<div class='macro-monitor-blocks'>{''.join(block_html)}</div>", unsafe_allow_html=True)

    st.markdown("### Eventos da Semana")
    if top_events:
        rows = []
        for event in top_events:
            score = float(event.get("weighted_score") or 0)
            color = _macro_block_color(score)
            date_time = html.escape(f"{event.get('date', '')} {event.get('time', '')}".strip())
            currency = html.escape(str(event.get("currency", "---")))
            title = html.escape(str(event.get("event", "Evento")))
            status = html.escape(str(event.get("status", "---")))
            actual = html.escape(str(event.get("actual", "---")))
            forecast = html.escape(str(event.get("forecast", "---")))
            previous = html.escape(str(event.get("previous", "---")))
            interp = html.escape(str(event.get("interpretation", "---")))
            rows.append(
                textwrap.dedent(f"""
                <div class="macro-event-row">
                    <div style="color:#94A3B8; font-size:.76rem; font-weight:800;">{date_time}</div>
                    <div style="color:#F8FAFC; font-weight:900;">{currency}</div>
                    <div><b>{title}</b><br><span class="macro-badge">{status}</span></div>
                    <div style="color:{color}; font-weight:950;">{score:+.2f}</div>
                    <div style="color:#CBD5E1; font-size:.8rem;">Atual {actual} | Proj. {forecast} | Ant. {previous}<br>{interp}</div>
                </div>
                """).strip()
            )
        st.markdown(f"<div class='macro-events'>{''.join(rows)}</div>", unsafe_allow_html=True)
    else:
        st.info("Sem eventos USD/BRL relevantes carregados para esta semana.")

    with st.expander("Séries FRED usadas no cálculo"):
        if series:
            df = pd.DataFrame(series)
            cols = ["block", "series_id", "name", "date", "value", "previous", "delta", "z_score", "percentile", "score", "reading"]
            existing = [col for col in cols if col in df.columns]
            st.dataframe(df[existing], use_container_width=True, hide_index=True)
        else:
            st.warning("Nenhuma série FRED carregada. Verifique `FRED_API_KEY` nos secrets.")
    errors = payload.get("errors") or []
    if errors:
        with st.expander("Avisos de dados"):
            for err in errors:
                st.caption(str(err))


@st.cache_data(ttl=3600, show_spinner=False)
def _fetch_renda_fixa_tesouro_cached():
    from execution.renda_fixa_br import fetch_tesouro_data, save_tesouro_cache

    payload = fetch_tesouro_data()
    save_tesouro_cache(payload)
    return payload


@st.cache_data(ttl=21600, show_spinner=False)
def _fetch_renda_fixa_selic_history():
    from execution.monitor_br import _fetch_bcb_series

    return _fetch_bcb_series(432, 90)


def pagina_renda_fixa_br():
    """Panorama de renda fixa com preços/taxas oficiais do Tesouro e curva DI."""
    from execution.renda_fixa_br import historical_delta, latest_rows, load_tesouro_cache, pu_history_coverage, title_history

    st.title("RENDAFIXABR")
    st.caption("Panorama da renda fixa brasileira · Tesouro Direto, Selic e curva DI")
    render_live_market_context("Referências externas ao vivo · Treasuries dos EUA", (
        ("EUA 2 anos", ("FRED:DGS2", "US 02Y (Yield)", "US02Y"), "yield"),
        ("EUA 10 anos", ("^TNX", "US 10Y (Yield)", "US10Y"), "yield"),
        ("EUA 30 anos", ("^TYX", "US 30Y (Yield)", "US30Y"), "yield"),
    ))
    st.caption("Referências internacionais sintéticas/indicativas; não substituem taxas oficiais brasileiras do Tesouro, Selic ou DI.")

    payload = load_tesouro_cache()
    refresh_col, source_col = st.columns([1, 2])
    with refresh_col:
        refresh = st.button("Atualizar dados do Tesouro", type="primary", use_container_width=True, key="renda_fixa_refresh")
    with source_col:
        st.caption("Fonte oficial diária · atualização pode refletir a manhã do pregão, não cotação em tempo real.")

    coverage = pu_history_coverage(payload) if payload else {"current_securities": 0, "covered_securities": 0}
    stale_history_cache = bool(payload and coverage["current_securities"] and not coverage["covered_securities"])
    if refresh or not payload or stale_history_cache:
        with st.spinner("Baixando histórico oficial de preços e taxas do Tesouro Direto..."):
            try:
                if refresh or stale_history_cache:
                    _fetch_renda_fixa_tesouro_cached.clear()
                payload = _fetch_renda_fixa_tesouro_cached()
                coverage = pu_history_coverage(payload)
            except Exception as exc:
                st.error(f"Não foi possível atualizar os dados oficiais do Tesouro: {exc}")
                payload = payload or load_tesouro_cache()
                coverage = pu_history_coverage(payload) if payload else coverage

    if not payload:
        st.info("Ainda não há dados do Tesouro em cache. Tente atualizar novamente mais tarde.")
        return

    rows = payload.get("rows") or []
    current_rows = latest_rows(payload)
    source_date = payload.get("latest_date") or "indisponível"
    st.caption(f"Data-base dos preços e taxas: {source_date} · recebido {payload.get('updated_at', 'horário indisponível')} · Tesouro Transparente (ODbL)")
    st.caption(f"Histórico para alertas: {coverage['covered_securities']} de {coverage['current_securities']} títulos atuais com pelo menos {coverage['minimum_observations']} observações válidas.")

    try:
        selic_rows = _fetch_renda_fixa_selic_history()
    except Exception:
        selic_rows = []
    selic = selic_rows[-1] if selic_rows else {}
    previous_selic = selic_rows[-2] if len(selic_rows) > 1 else {}
    selic_delta = float(selic["value"]) - float(previous_selic["value"]) if selic and previous_selic else None

    try:
        di_payload = fetch_di_futuro_cached_for_ui() or {}
        di_rows = di_payload.get("principais") or []
    except Exception:
        di_payload = {}
        di_rows = []
    full_di_contracts = extract_di_contracts(di_payload)
    di_front = full_di_contracts[0] if full_di_contracts else (di_rows[0] if di_rows else {})

    metric_cols = st.columns(4)
    with metric_cols[0]:
        st.metric("Selic meta", f"{selic['value']:.2f}% a.a." if selic else "--", f"{selic_delta:+.2f} p.p." if selic_delta is not None else None)
        st.caption(f"BCB SGS 432 · {selic.get('date', 'data indisponível')}")
    with metric_cols[1]:
        st.metric("DI curto", f"{float(di_front.get('rate', di_front.get('price'))):.2f}%" if di_front and di_front.get("rate", di_front.get("price")) is not None else "--")
        di_front_state = {"fresh": "atual", "stale": "atrasado", "unknown": "horário indisponível"}.get(di_front.get("market_status"), "horário indisponível")
        st.caption(f"{di_front.get('symbol', 'DI Futuro')} · {di_payload.get('source', 'fonte indisponível')} · {di_front_state}")
    with metric_cols[2]:
        ipca_rows = [row for row in rows if "IPCA" in row["title"].upper() and row["date"] == source_date]
        longest_ipca = max(ipca_rows, key=lambda row: row["maturity"], default={})
        st.metric("Tesouro IPCA+ mais longo", f"{longest_ipca['buy_rate']:.2f}% + IPCA" if longest_ipca.get("buy_rate") is not None else "--")
        st.caption(f"Venc. {longest_ipca.get('maturity', '--')} · taxa de compra manhã")
    with metric_cols[3]:
        focus = fetch_app_state_cached("boletim_focus") or {}
        focus_year = str(datetime.now(ZoneInfo("America/Sao_Paulo")).year)
        focus_ipca = ((focus.get("years") or {}).get(focus_year) or {}).get("IPCA") or {}
        focus_value = focus_ipca.get("hoje")
        st.metric(f"Focus IPCA {focus_year}", f"{float(focus_value):.2f}%" if focus_value is not None else "--")
        st.caption(f"Boletim de {focus.get('publish_date', 'data indisponível')} · mediana, não meta")

    from execution.renda_fixa_br import build_fixed_income_intelligence

    all_di_contracts = full_di_contracts or di_rows
    intelligence = build_fixed_income_intelligence(
        payload,
        all_di_contracts,
        as_of=datetime.now(ZoneInfo("America/Sao_Paulo")).date(),
    )
    st.subheader("Inteligência de mercado")
    st.caption("Leitura quantitativa local · variações medianas em cinco pregões · sem recomendação automática.")
    st.info(intelligence["summary"])
    intelligence_cols = st.columns(4)
    with intelligence_cols[0]:
        value = intelligence["median_pu_change_5d"]
        st.metric("PU mediano · 5 pregões", f"{value:+.2f}%" if value is not None else "—", help=f"Mediana entre {intelligence['pu_observations']} séries de títulos com histórico suficiente.")
    with intelligence_cols[1]:
        value = intelligence["median_rate_change_5d"]
        st.metric("Taxa mediana · 5 pregões", f"{value:+.2f} p.p." if value is not None else "—", help=f"Variação mediana da taxa de compra em {intelligence['rate_observations']} séries.")
    with intelligence_cols[2]:
        value = intelligence["implied_inflation"]
        st.metric("Inflação implícita", f"{value:.2f}% a.a." if value is not None else "—", help=f"Estimativa por comparação de taxas nominais e reais com vencimentos próximos; {intelligence['inflation_pairs']} pares usados.")
    with intelligence_cols[3]:
        value = intelligence["di_slope"]
        st.metric("Inclinação da curva DI", f"{value:+.2f} p.p." if value is not None else "—", intelligence["di_curve_read"].capitalize() if value is not None else None, help=f"Diferença entre a taxa do contrato mais longo e a do mais curto; {intelligence['di_contracts']} vencimentos válidos.")
    if intelligence["families"]:
        family_frame = pd.DataFrame([{
            "Família": item["family"],
            "Títulos": item["securities"],
            "PU mediano · 5 pregões": f"{item['pu_change_5d']:+.2f}%" if item["pu_change_5d"] is not None else "—",
            "Taxa mediana · 5 pregões": f"{item['rate_change_5d']:+.2f} p.p." if item["rate_change_5d"] is not None else "—",
        } for item in intelligence["families"]])
        st.dataframe(family_frame, use_container_width=True, hide_index=True)
    st.caption(f"Base Tesouro: {intelligence['as_of']} · inflação implícita é uma aproximação de mercado, não previsão direta do IPCA.")

    st.subheader("Taxas e preços do Tesouro Direto")
    if current_rows:
        def title_group(title):
            normalized = title.upper()
            if "SELIC" in normalized:
                return "Tesouro Selic"
            if "IPCA" in normalized and "JUROS SEMESTRAIS" in normalized:
                return "Tesouro IPCA+ com juros semestrais"
            if "PREFIXADO" in normalized and "JUROS SEMESTRAIS" in normalized:
                return "Tesouro Prefixado com juros semestrais"
            if "IPCA" in normalized:
                return "Tesouro IPCA+"
            if "PREFIXADO" in normalized:
                return "Tesouro Prefixado"
            if "EDUCA" in normalized:
                return "Tesouro Educa+"
            if "RENDA+" in normalized or "RENDA +" in normalized:
                return "Tesouro RendA+"
            return "Outros títulos"

        def number_text(value, decimals=2, suffix=""):
            if value is None:
                return "—"
            return f"{float(value):,.{decimals}f}{suffix}".replace(",", "X").replace(".", ",").replace("X", ".")

        def change_text(value, decimals=2, suffix=""):
            if value is None:
                return "—"
            color = "#36D6A5" if value > 0 else "#FF7373" if value < 0 else "#94A3B8"
            return f'<span style="color:{color};">{value:+.{decimals}f}{suffix}</span>'

        grouped = {}
        for row in current_rows:
            grouped.setdefault(title_group(row["title"]), []).append(row)
        group_order = (
            "Tesouro Selic", "Tesouro Prefixado", "Tesouro IPCA+",
            "Tesouro Prefixado com juros semestrais", "Tesouro IPCA+ com juros semestrais",
            "Tesouro Educa+", "Tesouro RendA+", "Outros títulos",
        )
        st.markdown("""
        <style>
        .rf-list{border:1px solid #26364A;border-radius:7px;overflow:hidden;background:#0B1220;margin:4px 0 12px}
        .rf-header,.rf-row{display:grid;grid-template-columns:minmax(190px,2fr) repeat(4,minmax(115px,1fr));gap:12px;align-items:center;padding:9px 12px}
        .rf-header{background:#111B2A;color:#8FA3BB;font-size:.65rem;font-weight:800;text-transform:uppercase;border-bottom:1px solid #26364A}
        .rf-row{min-height:56px;border-bottom:1px solid #1D2A3A;color:#E7EEF7;font-size:.77rem}
        .rf-row:last-child{border-bottom:0}.rf-name{font-weight:800}.rf-maturity,.rf-sub{display:block;color:#8091A7;font-size:.64rem;margin-top:3px}
        .rf-num{font-variant-numeric:tabular-nums;font-weight:750}.rf-sub{font-weight:500}
        @media(max-width:760px){.rf-header{display:none}.rf-row{grid-template-columns:1fr 1fr;gap:7px}.rf-name{grid-column:1/-1;border-bottom:1px solid #1D2A3A;padding-bottom:6px}.rf-col:before{display:block;color:#8091A7;font-size:.58rem;text-transform:uppercase;margin-bottom:2px}.rf-buy:before{content:'Compra'}.rf-sell:before{content:'Venda'}.rf-pub:before{content:'PU compra'}.rf-puv:before{content:'PU venda'}}
        </style>
        """, unsafe_allow_html=True)
        for group in group_order:
            group_rows = grouped.get(group)
            if not group_rows:
                continue
            st.markdown(f"#### {html.escape(group)} <span style='color:#8292A8;font-size:.7em;font-weight:500'>· {len(group_rows)} títulos</span>", unsafe_allow_html=True)
            cells = ["<div class='rf-header'><div>Título / vencimento</div><div>Taxa de compra</div><div>Taxa de venda</div><div>PU compra</div><div>PU venda</div></div>"]
            for row in sorted(group_rows, key=lambda item: item["maturity"]):
                history = title_history(payload, row["title"], row["maturity"])
                rate_day, _ = historical_delta(history, row, "buy_rate", days=1)
                rate_year, _ = historical_delta(history, row, "buy_rate", days=365, tolerance_days=20)
                pu_day, _ = historical_delta(history, row, "buy_price", days=1)
                pu_year, _ = historical_delta(history, row, "buy_price", days=365, tolerance_days=20, relative=True)
                cells.append(
                    "<div class='rf-row'>"
                    f"<div class='rf-name'>{html.escape(row['title'])}<span class='rf-maturity'>Venc. {html.escape(row['maturity'])}</span></div>"
                    f"<div class='rf-col rf-buy'><span class='rf-num'>{number_text(row.get('buy_rate'), 2, '%')}</span>"
                    f"<span class='rf-sub'>Δ 1d {change_text(rate_day, 2, ' p.p.')} · 12m {change_text(rate_year, 2, ' p.p.')}</span></div>"
                    f"<div class='rf-col rf-sell'><span class='rf-num'>{number_text(row.get('sell_rate'), 2, '%')}</span></div>"
                    f"<div class='rf-col rf-pub'><span class='rf-num'>R$ {number_text(row.get('buy_price'), 2)}</span>"
                    f"<span class='rf-sub'>Δ 1d {change_text(pu_day, 2, ' R$')} · 12m {change_text(pu_year, 2, '%')}</span></div>"
                    f"<div class='rf-col rf-puv'><span class='rf-num'>R$ {number_text(row.get('sell_price'), 2)}</span></div>"
                    "</div>"
                )
            st.markdown(f"<div class='rf-list'>{''.join(cells)}</div>", unsafe_allow_html=True)
    else:
        st.warning("O arquivo não trouxe linhas para a data-base mais recente.")

    from execution.renda_fixa_br import detect_pu_spikes

    st.subheader("Alertas de alta incomum nos preços unitários")
    st.caption("Alertas usam o PU base da manhã (ou PU de compra se o PU base faltar), comparado ao histórico do mesmo título e vencimento. Pisos de disparo: 0,50% em 1 pregão, 1,50% em 5 e 3,00% em 20; o limite final também considera a volatilidade histórica do papel.")
    try:
        source_age_days = (datetime.now(ZoneInfo("America/Sao_Paulo")).date() - datetime.strptime(source_date, "%Y-%m-%d").date()).days
    except ValueError:
        source_age_days = None
    if source_age_days is not None and source_age_days > 7:
        st.warning(f"Alertas suspensos: a última data-base ({source_date}) está há {source_age_days} dias. Atualize os dados do Tesouro antes de interpretar movimentos.")
    else:
        pu_alerts = detect_pu_spikes(payload)
        if pu_alerts:
            shown_alerts = pu_alerts[:12]
            alert_frame = pd.DataFrame([{
                "Título": item["title"],
                "Vencimento": item["maturity"],
                "Janela": item["horizon_label"],
                "Alta do PU (%)": round(item["change_percent"], 2),
                "Limite adaptativo (%)": round(item["threshold_percent"], 2),
                "PU atual (R$)": round(item["current_price"], 2),
                "PU de referência (R$)": round(item["reference_price"], 2),
                "Data-base": item["date"],
            } for item in shown_alerts])
            st.dataframe(alert_frame, use_container_width=True, hide_index=True)
            if len(pu_alerts) > len(shown_alerts):
                st.caption(f"Mostrando os 12 movimentos mais fortes de {len(pu_alerts)} alertas calculados.")
        elif not coverage["covered_securities"]:
            st.warning("O cache atual não contém histórico diário suficiente. Atualize os dados do Tesouro para baixar novamente a série oficial completa.")
        else:
            st.success(f"Nenhuma alta incomum detectada na data-base {source_date} com o histórico disponível.")

    st.subheader("Histórico diário por título")
    choices = sorted({(row["title"], row["maturity"]) for row in current_rows if row.get("title") and row.get("maturity")})
    if choices:
        choice_labels = {f"{title} · {maturity}": (title, maturity) for title, maturity in choices}
        chosen_label = st.selectbox("Título e vencimento", list(choice_labels), key="renda_fixa_title_history")
        history = title_history(payload, *choice_labels[chosen_label])
        history_frame = pd.DataFrame(history)
        history_frame["date"] = pd.to_datetime(history_frame["date"])
        history_frame = history_frame.sort_values("date").set_index("date")
        price_tab, rate_tab = st.tabs(["Preço unitário", "Taxas"])
        with price_tab:
            price_columns = [column for column in ("buy_price", "sell_price", "base_price") if column in history_frame and history_frame[column].notna().any()]
            if price_columns:
                st.line_chart(history_frame[price_columns], use_container_width=True)
                st.caption("Série de PUs diários publicados pelo Tesouro Transparente; preços podem oscilar antes do vencimento.")
            else:
                st.info("Não há histórico de PU para este título e vencimento.")
        with rate_tab:
            rate_columns = [column for column in ("buy_rate", "sell_rate") if column in history_frame and history_frame[column].notna().any()]
            if rate_columns:
                st.line_chart(history_frame[rate_columns], use_container_width=True)
                st.caption("A taxa e o preço do título podem se mover em sentidos opostos devido à marcação a mercado.")
            else:
                st.info("Não há histórico de taxas para este título e vencimento.")
    else:
        st.info("Não há títulos disponíveis para montar o histórico.")

    from execution.renda_fixa_br import build_di_curve_rows

    curve_rows = build_di_curve_rows(
        all_di_contracts,
        as_of=datetime.now(ZoneInfo("America/Sao_Paulo")).date(),
    )
    st.markdown("#### EXPECTATIVA PARA JUROS ›")
    st.subheader("Curva DI: taxas implícitas por vencimento")
    st.caption("Taxas anualizadas (% a.a.) · cada ponto representa um contrato futuro DI vigente.")
    if curve_rows:
        import plotly.graph_objects as go

        x_values = [pd.to_datetime(item["maturity"]) for item in curve_rows]
        rates = [item["rate"] for item in curve_rows]
        floor = min(rates) - 0.25
        tick_indices = list(range(0, len(curve_rows), max(1, len(curve_rows) // 8)))
        figure = go.Figure()
        figure.add_trace(go.Scatter(
            x=x_values,
            y=[floor] * len(curve_rows),
            mode="lines",
            line={"width": 0, "color": "rgba(72, 210, 171, 0)"},
            hoverinfo="skip",
            showlegend=False,
        ))
        figure.add_trace(go.Scatter(
            x=x_values,
            y=rates,
            mode="lines+markers",
            name="Curva vigente",
            line={"color": "#48D2AB", "width": 3, "shape": "linear"},
            marker={"color": "#48D2AB", "size": 6, "line": {"color": "#0B1220", "width": 1}},
            fill="tonexty",
            fillcolor="rgba(72, 210, 171, 0.10)",
            customdata=[[item["symbol"], item["last_trade"], item["source"]] for item in curve_rows],
            hovertemplate="<b>%{customdata[0]}</b><br>Vencimento %{x|%d/%m/%Y}<br>Taxa %{y:.3f}% a.a.<br>Último negócio %{customdata[1]}<br>Fonte %{customdata[2]}<extra></extra>",
        ))
        figure.update_layout(
            height=390,
            margin={"l": 12, "r": 14, "t": 22, "b": 38},
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="#0B1220",
            font={"color": "#CBD5E1", "family": "Arial, sans-serif", "size": 11},
            showlegend=False,
            hovermode="x",
            xaxis={
                "title": "Vencimentos",
                "type": "date",
                "tickmode": "array",
                "tickvals": [x_values[index] for index in tick_indices],
                "ticktext": [curve_rows[index]["label"] for index in tick_indices],
                "showgrid": True,
                "gridcolor": "#1C2938",
                "linecolor": "#34465A",
            },
            yaxis={
                "title": "% ao ano",
                "range": [floor, max(rates) + 0.25],
                "ticksuffix": "%",
                "showgrid": True,
                "gridcolor": "#1C2938",
                "linecolor": "#34465A",
                "zeroline": False,
            },
        )
        st.plotly_chart(figure, use_container_width=True, config={"displayModeBar": False})
        curve_updated = di_payload.get("updated_at")
        curve_source = di_payload.get("source", "DI Futuro")
        st.caption(f"Fonte: {curve_source} · snapshot {curve_updated or 'sem horário informado'} · {len(curve_rows)} vencimentos plotados")
        try:
            updated_dt = datetime.fromisoformat(str(curve_updated).replace("Z", "+00:00"))
            if updated_dt.tzinfo is None:
                updated_dt = updated_dt.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
            age_hours = (datetime.now(ZoneInfo("America/Sao_Paulo")) - updated_dt.astimezone(ZoneInfo("America/Sao_Paulo"))).total_seconds() / 3600
            if age_hours > 24:
                st.warning(f"O snapshot da curva tem {age_hours:.0f} horas. Confira o último negócio de cada contrato antes de usar como referência atual.")
        except (TypeError, ValueError):
            pass
    else:
        st.info("Curva DI indisponível ou sem contratos vigentes nesta atualização; os dados do Tesouro continuam disponíveis.")

    st.caption("Informação de mercado para acompanhamento; não constitui recomendação de investimento. Preços e taxas são distintos de rentabilidade garantida em resgate antecipado.")


def pagina_monitor_br():
    """Painel deterministico de macroeconomia brasileira."""
    st.title("MONITOR BR")
    st.caption("Brasil: dados oficiais do BCB e IBGE, expectativas Focus e leitura de mercado/curva DI.")
    render_live_market_context("Fatores Brasil e externos ao vivo", (
        ("USD/BRL", ("BRL=X", "USDBRL"), "price"),
        ("EWZ", ("EWZ",), "price"),
        ("Petróleo Brent", ("BZ=F", "Brent"), "price"),
        ("Treasury 10Y", ("^TNX", "US 10Y (Yield)", "US10Y"), "yield"),
    ))

    from execution.monitor_br import build_monitor_br_payload, load_monitor_br_cache, save_monitor_br_cache
    from execution.monitor_br_briefing import build_monitor_br_briefing
    from execution.monitor_br_vintages import (
        latest_monitor_br_revisions,
        load_monitor_br_vintages_cache,
        merge_monitor_br_vintages,
        save_monitor_br_vintages_cache,
    )

    refresh = st.button("Atualizar Monitor BR", type="primary", use_container_width=True, key="monitor_br_refresh")
    payload = load_monitor_br_cache()
    if refresh:
        with st.spinner("Consultando BCB e IBGE e atualizando a leitura brasileira..."):
            try:
                global_data = get_global_markets_data()
                focus_data = fetch_app_state_cached("boletim_focus")
                flow_data = fetch_app_state_cached("fluxo_estrangeiro_b3")
                calendar_data = get_calendar_data() or []
                calendar_history = fetch_app_state_cached("calendario_economico_historico")
                di_data = fetch_di_futuro_cached_for_ui()
                fresh = build_monitor_br_payload(global_data, focus_data, di_data, flow_data, calendar_data, calendar_history)
                if not any(fresh.get("official", {}).get(key, {}).get("value") is not None for key in ("selic", "ipca", "ibc_br")):
                    if payload:
                        st.warning("As fontes oficiais falharam nesta tentativa; mantendo a última leitura salva.")
                    else:
                        payload = fresh
                else:
                    payload = fresh
                    save_monitor_br_cache(payload)
                    existing_vintages = fetch_app_state_cached("monitor_br_vintages") or load_monitor_br_vintages_cache() or {}
                    vintages = merge_monitor_br_vintages(existing_vintages, payload.get("official_history"))
                    save_monitor_br_vintages_cache(vintages)
                    st.session_state["monitor_br_vintages"] = vintages
                    saved, sync_warning = sync_app_state_value("monitor_br_vintages", vintages)
                    if not saved:
                        st.session_state["monitor_br_vintages_sync_warning"] = sync_warning
                    fetch_app_state_cached.clear()
            except Exception as exc:
                st.error(f"Não foi possível atualizar o Monitor BR: {exc}")
    if not payload:
        briefing = build_monitor_br_briefing({})
        with st.container(border=True):
            st.subheader(briefing["title"])
            st.caption(briefing["intro"])
            st.info(briefing["empty_message"])
        return

    def fmt(value, suffix="", digits=2):
        try:
            return f"{float(value):,.{digits}f}{suffix}".replace(",", "X").replace(".", ",").replace("X", ".")
        except (TypeError, ValueError):
            return "---"

    official = payload.get("official", {})
    market = payload.get("market", {})
    focus = payload.get("focus", {})
    derived = payload.get("derived", {})
    updated = html.escape(str(payload.get("updated_at", "---")).replace("T", " ")[:19])
    st.caption(f"Leitura atualizada em {updated} (horário de Brasília). Frequências variam por indicador; consulte a data de referência em cada série.")

    briefing = build_monitor_br_briefing(payload)
    with st.container(border=True):
        st.subheader(briefing["title"])
        st.caption(briefing["intro"])
        if briefing["points"]:
            for point in briefing["points"]:
                st.markdown(f"**{point['title']}.** {point['text']}")
                st.caption(f"Referência: {point['reference']}")
            st.caption("Leitura baseada nos últimos dados disponíveis; diferenças de período podem ocorrer entre fontes. É um resumo informativo, não uma recomendação de investimento.")
        else:
            st.info(briefing["empty_message"])

    st.markdown("### Política monetária · dados e comunicação oficial")
    policy = payload.get("monetary_policy") or {}
    policy_cols = st.columns(4)
    policy_selic = policy.get("selic") or official.get("selic") or {}
    next_meeting = policy.get("next_meeting") or {}
    horizons = policy.get("focus_horizons") or {}
    current_year = str(datetime.now(ZoneInfo("America/Sao_Paulo")).year)
    next_year = str(int(current_year) + 1)
    current_focus_ipca = (horizons.get(current_year) or {}).get("IPCA") or {}
    next_focus_ipca = (horizons.get(next_year) or {}).get("IPCA") or {}
    policy_metrics = [
        ("Selic observada", fmt(policy_selic.get("value"), "% a.a."), policy_selic.get("date") or "BCB SGS 432"),
        (f"Focus IPCA {current_year}", fmt(current_focus_ipca.get("value"), "%"), f"Publicação {policy.get('focus_publish_date') or 'indisponível'}"),
        (f"Focus IPCA {next_year}", fmt(next_focus_ipca.get("value"), "%"), f"Publicação {policy.get('focus_publish_date') or 'indisponível'}"),
        ("Próxima decisão do Copom", next_meeting.get("decision_date", "Sem calendário"), f"Reunião inicia {next_meeting.get('meeting_start', '---')}"),
    ]
    for col, (label, value, detail) in zip(policy_cols, policy_metrics):
        with col:
            st.metric(label, value)
            st.caption(detail)
    if next_meeting.get("source_url"):
        st.markdown(f"[Calendário oficial do BCB]({next_meeting['source_url']})")
    focus_table_rows = []
    for year, values in sorted(horizons.items()):
        row = {"Ano": year}
        for key, label in (("IPCA", "IPCA (%)"), ("Selic", "Selic (%)"), ("PIB", "PIB (%)"), ("Cambio", "Câmbio (R$/US$)")):
            item = values.get(key) or {}
            row[label] = item.get("value")
            row[f"Δ 4 sem. · {label}"] = item.get("delta_4w")
        focus_table_rows.append(row)
    if focus_table_rows:
        with st.expander("Expectativas Focus por horizonte", expanded=False):
            st.dataframe(pd.DataFrame(focus_table_rows), use_container_width=True, hide_index=True)
            st.caption("Medianas do Focus e variação frente a quatro semanas; são expectativas reportadas ao BCB, não projeções do Copom.")
    copom_documents = policy.get("documents") or []
    if copom_documents:
        with st.expander("Atas recentes do Copom", expanded=False):
            for index, document in enumerate(copom_documents[:5]):
                st.markdown(f"- [{document.get('title', 'Ata do Copom')}]({document.get('document_url')}) · {document.get('published_at', 'data não informada')}")
                if index < 2 and document.get("sections"):
                    with st.container(border=True):
                        st.caption("Ata mais recente" if index == 0 else "Ata imediatamente anterior")
                        for section in document["sections"]:
                            st.markdown(f"**{section['section']}**  \n{section['excerpt']}")
                elif index < 2 and document.get("text_error"):
                    st.caption(f"Não foi possível extrair o texto desta ata: {document['text_error']}")
            st.caption("Trechos extraídos do HTML oficial do BCB; use os links para consultar o documento integral. A extração organiza o texto, sem atribuir nota ou recomendação.")

    cols = st.columns(4)
    kpis = [
        ("Selic meta", official.get("selic", {}), "% a.a."),
        ("IPCA mensal · BCB", official.get("ipca", {}), "% m/m"),
        ("IPCA mensal · IBGE", official.get("ibge_ipca_monthly") or {}, "% m/m"),
        ("IBC-Br dessazonalizado", official.get("ibc_br", {}), " índice"),
    ]
    for col, (label, item, unit) in zip(cols, kpis):
        with col:
            value = item.get("value")
            st.metric(label, fmt(value, unit), delta=fmt(item.get("delta"), " p.p." if unit.startswith("%") else "", 3) if item.get("delta") is not None else None)
            st.caption(f"{item.get('date', 'Sem referência')} · {item.get('source', 'BCB SGS')} · {item.get('frequency', 'mensal')}")

    st.markdown("### Histórico de indicadores oficiais")
    st.caption("Valores observados publicados por BCB/IBGE. São séries estatísticas, não consenso de mercado nem histórico de revisões do calendário econômico.")
    official_history = payload.get("official_history") or {}
    history_series = official_history.get("series") or []
    if history_series:
        labels = {item["name"]: item for item in history_series}
        selected_history_name = st.selectbox(
            "Indicador",
            list(labels),
            key="monitor_br_history_indicator",
        )
        selected_history = labels[selected_history_name]
        history_rows = selected_history.get("observations") or []
        history_frame = pd.DataFrame(history_rows)
        if not history_frame.empty:
            history_frame["date"] = history_frame["date"].astype(str)
            history_frame = history_frame.sort_values("date")
            st.caption(f"{selected_history.get('topic')} · {selected_history.get('source')} · {len(history_rows)} observações · {history_rows[0]['date']} a {history_rows[-1]['date']}")
            st.line_chart(history_frame.set_index("date")[["value"]], y_label=selected_history.get("unit"), use_container_width=True)
            display_history = history_frame.sort_values("date", ascending=False).head(12).rename(columns={"date": "Período", "value": f"Valor ({selected_history.get('unit')})"})
            st.dataframe(display_history[["Período", f"Valor ({selected_history.get('unit')})"]], use_container_width=True, hide_index=True)
    else:
        st.info("Histórico oficial indisponível nesta atualização. Use Atualizar Monitor BR para tentar novamente.")
    history_errors = official_history.get("errors") or []
    if history_errors:
        with st.expander("Fontes históricas indisponíveis"):
            for error in history_errors:
                st.caption(str(error))

    st.markdown("### Composição do IPCA · grupos e pesos")
    ipca_groups = [item for item in history_series if str(item.get("key", "")).startswith("ipca_group_")]
    ipca_group_rows = []
    for item in ipca_groups:
        observations = item.get("observations") or []
        if not observations:
            continue
        latest = observations[-1]
        previous = observations[-2] if len(observations) > 1 else {}
        ipca_group_rows.append({
            "Grupo": item.get("name"),
            "Referência": latest.get("date"),
            "Variação mensal (%)": latest.get("value"),
            "Δ vs. mês anterior (p.p.)": round(latest["value"] - previous["value"], 3) if previous.get("value") is not None else None,
            "Peso no IPCA (%)": latest.get("weight"),
            "Contribuição aprox. (p.p.)": latest.get("contribution_pp_approx"),
        })
    if ipca_group_rows:
        ipca_group_rows.sort(key=lambda row: abs(row.get("Contribuição aprox. (p.p.)") or 0), reverse=True)
        st.dataframe(pd.DataFrame(ipca_group_rows), use_container_width=True, hide_index=True)
        st.caption("Contribuição aproximada = variação mensal do grupo × peso mensal ÷ 100. Não substitui a contribuição oficial calculada pelo IBGE; pesos podem ser atualizados.")
    else:
        st.info("Componentes do IPCA indisponíveis nesta atualização; as demais séries continuam sendo exibidas.")

    st.markdown("### Crédito · condições financeiras")
    credit_series = [item for item in history_series if str(item.get("key", "")).startswith("credit_")]
    if credit_series:
        credit_cols = st.columns(min(4, len(credit_series)))
        for col, item in zip(credit_cols, credit_series):
            observations = item.get("observations") or []
            latest = observations[-1] if observations else {}
            previous = observations[-2] if len(observations) > 1 else {}
            unit = item.get("unit", "")
            with col:
                change = latest.get("value") - previous.get("value") if latest.get("value") is not None and previous.get("value") is not None else None
                st.metric(item.get("name", "Crédito"), fmt(latest.get("value"), f" {unit}"), delta=fmt(change, "", 3) if change is not None else None)
                st.caption(f"{latest.get('date', 'sem referência')} · {item.get('source', 'BCB SGS')}")
        st.caption("Saldo e concessões em R$ milhões; juros em % ao ano; inadimplência considera atrasos acima de 90 dias. A variação mostrada compara observações consecutivas da série.")
    else:
        st.info("Séries de crédito do BCB indisponíveis nesta atualização.")

    vintages = st.session_state.get("monitor_br_vintages") or fetch_app_state_cached("monitor_br_vintages") or load_monitor_br_vintages_cache() or {}
    revision_rows = latest_monitor_br_revisions(vintages)
    vintage_warning = st.session_state.pop("monitor_br_vintages_sync_warning", "")
    with st.expander(f"Histórico de vintages e revisões · {vintages.get('observation_count', 0)} observações arquivadas"):
        st.caption(f"Arquivo atualizado em {vintages.get('updated_at', 'ainda não criado')}. Os valores são as versões vistas pelo Monitor BR em cada coleta; revisões anteriores à primeira coleta não são recuperadas retroativamente.")
        if revision_rows:
            st.dataframe(pd.DataFrame(revision_rows), use_container_width=True, hide_index=True)
        else:
            st.caption("Nenhuma revisão diferente foi observada até agora. A primeira atualização cria a linha de base do arquivo.")
        if vintage_warning:
            st.warning(f"Arquivo salvo localmente, mas não foi possível sincronizar no Supabase: {vintage_warning}")

    st.markdown("### Leitura do mercado brasileiro")
    market_cols = st.columns(3)
    for col, key, title in zip(market_cols, ("IBOV", "USD/BRL"), ("Ibovespa", "Dólar/real")):
        item = market.get(key) or {}
        with col:
            st.metric(title, fmt(item.get("price")), delta=fmt(item.get("change"), "%") if item.get("change") is not None else None)
            age = item.get("age_seconds")
            freshness = item.get("freshness", "sem horário")
            age_label = f" · {int(age // 60)} min" if isinstance(age, (int, float)) else ""
            st.caption(f"Fonte: {item.get('source', 'snapshot central')} · {freshness}{age_label} · referência {item.get('source_timestamp') or item.get('updated_at') or 'não informada'}")

    st.markdown("### Expectativas Focus · ano corrente")
    st.caption(f"Fonte: {focus.get('source', 'Banco Central do Brasil · Boletim Focus')} · publicação {focus.get('publish_date') or 'não disponível'} · recebido {focus.get('updated_at') or 'horário não informado'}")
    try:
        focus_date = datetime.strptime(str(focus.get("publish_date")), "%Y-%m-%d").date()
        if (datetime.now(ZoneInfo("America/Sao_Paulo")).date() - focus_date).days > 7:
            st.warning("Boletim Focus em cache há mais de 7 dias; as expectativas exibidas podem estar desatualizadas.")
    except (TypeError, ValueError):
        st.warning("Data de publicação do Boletim Focus não disponível no cache.")
    focus_cols = st.columns(4)
    focus_names = [("IPCA", "%"), ("Selic", "%"), ("PIB", "%"), ("Cambio", " R$/US$")]
    for col, (key, suffix) in zip(focus_cols, focus_names):
        item = (focus.get("indicators") or {}).get(key, {})
        with col:
            delta = item.get("delta_4w")
            st.metric(key, fmt(item.get("value"), suffix), delta=fmt(delta, " p.p.", 2) if delta is not None else None)
            st.caption(f"Boletim {focus.get('publish_date') or 'sem cache'} · {focus.get('year') or datetime.now().year}")

    st.markdown("### Fluxo estrangeiro na B3")
    flow = payload.get("foreign_flow") or {}
    st.caption(f"Fonte: {flow.get('source') or 'Dados de Mercado'} · atualizado {flow.get('updated_at') or 'sem horário informado'} · valores originais em R$ mil, exibidos em R$ milhões.")
    latest_flow = flow.get("latest") or {}
    try:
        flow_date = datetime.strptime(str(latest_flow.get("date")), "%Y-%m-%d").date()
        if (datetime.now(ZoneInfo("America/Sao_Paulo")).date() - flow_date).days > 7:
            st.warning("O último registro de fluxo tem mais de 7 dias corridos. Os acumulados refletem somente os pregões disponíveis no cache.")
    except (TypeError, ValueError):
        pass
    flow_cols = st.columns(3)
    flow_metrics = [
        ("Último pregão · " + str(latest_flow.get("date") or "sem dado"), latest_flow.get("foreigners_thousands")),
        ("Acumulado · 5 pregões", flow.get("sum_5d_thousands")),
        ("Acumulado · 20 pregões", flow.get("sum_20d_thousands")),
    ]
    for col, (label, value) in zip(flow_cols, flow_metrics):
        with col:
            amount_millions = float(value) / 1000 if value is not None else None
            st.metric(label, f"R$ {fmt(amount_millions, ' mi', 2)}" if amount_millions is not None else "---")
    flow_records = flow.get("records") or []
    if flow_records:
        flow_frame = pd.DataFrame(flow_records[:20]).sort_values("date")
        flow_frame["Fluxo estrangeiro (R$ mi)"] = flow_frame["foreigners_thousands"] / 1000
        st.bar_chart(flow_frame.set_index("date")[["Fluxo estrangeiro (R$ mi)"]], use_container_width=True)
        st.caption(f"Janela mais recente disponível: {len(flow_records[:20])} registros de pregão, do {flow_frame['date'].iloc[0]} ao {flow_frame['date'].iloc[-1]}. Saldo positivo indica entrada líquida; negativo, saída líquida.")
    else:
        st.info("Fluxo estrangeiro ainda não disponível no estado compartilhado. A atualização depende do coletor agendado.")

    st.markdown("### Calendário macroeconômico brasileiro")
    calendar_br = payload.get("calendar_br") or {}
    history_meta = payload.get("calendar_history") or {}
    st.caption(f"Calendário de mercado + IBGE oficial · {history_meta.get('event_count', 0)} eventos arquivados, {history_meta.get('official_release_count', 0)} datas IBGE · cobertura {calendar_br.get('earliest_date') or '---'} a {calendar_br.get('latest_date') or '---'} · arquivo atualizado {history_meta.get('updated_at') or 'não disponível'}")
    if str(history_meta.get("ibge_calendar_status", "")).startswith("unavailable"):
        st.warning("A API oficial de calendário do IBGE não respondeu na última tentativa; as datas IBGE em cache foram preservadas.")
    try:
        calendar_latest = datetime.strptime(str(calendar_br.get("latest_released_date")), "%Y-%m-%d").date()
        if (datetime.now(ZoneInfo("America/Sao_Paulo")).date() - calendar_latest).days > 7:
            st.warning("O último evento brasileiro divulgado tem mais de 7 dias. A leitura representa apenas o histórico disponível, não o cenário de hoje.")
    except (TypeError, ValueError):
        st.info("Não há eventos brasileiros classificados no calendário atual. Confira se a fonte está atualizada e se os eventos usam moeda BRL.")
    if str(history_meta.get("backfill_status", "")).startswith(("unavailable", "empty_response")):
        st.warning("O backfill histórico do Investing está indisponível. O calendário oficial do IBGE fornece datas de divulgação e referência; consenso/realizado do provedor de mercado só ficam históricos à medida que são arquivados.")

    topic_groups = calendar_br.get("groups") or {}
    for topic, label in (
        ("inflation", "Inflação"),
        ("consumption_activity", "Consumo e atividade"),
        ("labor", "Mercado de trabalho"),
        ("monetary_policy", "Política monetária"),
        ("credit", "Crédito"),
        ("external", "Setor externo"),
        ("fiscal", "Fiscal e dívida"),
    ):
        events = topic_groups.get(topic) or []
        with st.expander(f"{label} · {len(events)} eventos", expanded=topic in {"inflation", "consumption_activity", "labor"}):
            if events:
                st.dataframe(pd.DataFrame(events[:8])["date time event reference_period actual forecast previous movement_vs_previous comparison status source".split()], use_container_width=True, hide_index=True)
                st.caption("‘Movimento vs. anterior’ compara o realizado com o valor anterior informado pelo calendário. ‘Comparação’ mede a surpresa contra o consenso; nenhuma das duas substitui uma série histórica oficial.")
            else:
                st.caption("Nenhum evento deste tema encontrado no calendário disponível.")

    st.markdown("### Curva de juros futuros · DI")
    curve = payload.get("di_curve") or []
    if curve:
        curve_rows = [{
            "Contrato": item.get("symbol"),
            "Taxa (%)": item.get("rate", item.get("price")),
            "Vencimento": item.get("maturity") or item.get("maturity_date"),
            "Último negócio": item.get("last_trade") or item.get("source_timestamp") or "horário indisponível",
            "Estado": {"fresh": "Atual", "stale": "Atrasado", "unknown": "Horário indisponível"}.get(item.get("market_status"), "Horário indisponível"),
            "Fonte": item.get("source"),
        } for item in curve]
        st.dataframe(pd.DataFrame(curve_rows), use_container_width=True, hide_index=True)
        st.caption(f"{sum(item.get('market_status') == 'fresh' for item in curve)} de {len(curve)} contratos com negócio nos últimos 30 minutos.")
        spread = derived.get("selic_di_spread_pp")
        if spread is not None:
            st.caption(f"DI de vértice curto menos Selic meta: {fmt(spread, ' p.p.', 3)}. É diferença entre taxas, não previsão direta da próxima decisão do Copom.")
    else:
        st.info("Curva DI indisponível no snapshot atual.")

    st.markdown("### Contexto e limitações")
    ibc_delta = official.get("ibc_br", {}).get("delta")
    ipca_delta = official.get("ipca", {}).get("delta")
    observations = []
    if ipca_delta is not None:
        observations.append("A variação mensal mais recente do IPCA no BCB " + ("subiu" if ipca_delta > 0 else "caiu" if ipca_delta < 0 else "ficou estável") + f" em relação ao mês anterior ({fmt(ipca_delta, ' p.p.', 3)}).")
    if ibc_delta is not None:
        observations.append("O índice do IBC-Br " + ("avançou" if ibc_delta > 0 else "recuou" if ibc_delta < 0 else "ficou estável") + f" ante a leitura mensal anterior ({fmt(ibc_delta, '', 3)} ponto).")
    if derived.get("selic_di_spread_pp") is not None:
        spread = derived["selic_di_spread_pp"]
        observations.append(f"O vértice DI curto está {fmt(abs(spread), ' p.p.', 3)} {'acima' if spread > 0 else 'abaixo'} da Selic meta observada.")
    if observations:
        for item in observations:
            st.write(f"- {item}")
    else:
        st.info("Aguardando dados suficientes para uma leitura comparativa. Não inferimos tendência sem duas observações válidas.")
    st.caption("Os números descrevem observações publicadas e cotações do snapshot. Esta página não representa recomendação de investimento.")

    errors = payload.get("errors") or []
    if errors:
        with st.expander("Fontes indisponíveis ou avisos"):
            for error in errors:
                st.caption(error)


@st.fragment(run_every=300)
def render_terminal_global_latest_report():
    """Exibe no Terminal Global o mesmo ultimo report salvo no Market Report."""
    if st.button(
        "Atualizar analise",
        type="primary",
        use_container_width=True,
        key="terminal_global_market_report_refresh",
    ):
        with st.spinner("Atualizando Market Report..."):
            try:
                import json as _json
                from execution.market_report import generate_market_report

                try:
                    for secret_key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
                        secret_value = st.secrets.get(secret_key, "")
                        if secret_value:
                            os.environ[secret_key] = secret_value
                except Exception:
                    pass

                snapshots = {
                    "mercados_globais.json": get_global_markets_data(),
                    "dados_mercado.json": fetch_app_state_cached("dados_mercado"),
                    "calendario_economico.json": get_calendar_data(),
                }
                for path, value in snapshots.items():
                    if value:
                        with open(path, "w", encoding="utf-8") as snapshot_file:
                            _json.dump(value, snapshot_file, ensure_ascii=False, indent=2)

                generated = generate_market_report(force=True)
                if not generated:
                    st.error("Nao foi possivel gerar uma nova analise agora.")
                else:
                    st.session_state["tg_report_last_generated"] = generated
                    sync_warnings = []
                    if supabase:
                        for state_key, paths in {
                            "market_report": ["market_report.json", "execution/market_report.json"],
                            "market_report_daily": ["market_report_daily.json", "execution/market_report_daily.json"],
                            "calendario_economico": ["calendario_economico.json", "execution/calendario_economico.json"],
                        }.items():
                            for path in paths:
                                if os.path.exists(path):
                                    with open(path, "r", encoding="utf-8") as state_file:
                                        ok, warning = sync_app_state_value(state_key, _json.load(state_file))
                                    if warning:
                                        sync_warnings.append(f"{state_key}: {warning}")
                                    break
                    fetch_app_state_cached.clear()
                    fetch_app_state_fast.clear()
                    if sync_warnings:
                        st.session_state["tg_report_refresh_warning"] = "Analise gerada, com aviso ao salvar: " + " | ".join(sync_warnings[:2])
                    elif supabase:
                        st.session_state["tg_report_refresh_success"] = "Analise atualizada e salva."
                    else:
                        st.session_state["tg_report_refresh_warning"] = "Analise atualizada nesta sessao, mas o Supabase esta indisponivel."
                    st.rerun()
            except Exception as error:
                st.error(f"Erro ao atualizar Market Report: {error}")

    refresh_success = st.session_state.pop("tg_report_refresh_success", "")
    refresh_warning = st.session_state.pop("tg_report_refresh_warning", "")
    if refresh_success:
        st.success(refresh_success)
    if refresh_warning:
        st.warning(refresh_warning)

    latest_report = st.session_state.get("tg_report_last_generated") or fetch_app_state_cached("market_report")
    if not isinstance(latest_report, dict) or not latest_report.get("report"):
        daily_data = fetch_app_state_cached("market_report_daily")
        daily_reports = daily_data.get("reports", []) if isinstance(daily_data, dict) else []
        valid_reports = [item for item in daily_reports if isinstance(item, dict) and item.get("report")]
        latest_report = valid_reports[-1] if valid_reports else None

    st.markdown("<div id='tg-ultimo-report'></div>", unsafe_allow_html=True)
    st.markdown("#### Ultimo Market Report")
    if not latest_report:
        st.info("Nenhum Market Report disponivel no momento.")
        return

    slot_label = sanitize_text(str(latest_report.get("slot_label") or "Market Report")).upper()
    updated_at = sanitize_text(str(latest_report.get("updated_at") or "---"))
    provider = sanitize_text(str(latest_report.get("provider") or "---"))
    header_html = f"""
        <div style="background:#0A0A0A; border:1px solid #1E293B; border-top:4px solid #FF9800; padding:16px 18px; border-radius:7px; margin-bottom:14px;">
            <div style="display:flex; justify-content:space-between; gap:14px; align-items:flex-start; flex-wrap:wrap;">
                <div>
                    <div style="color:#94A3B8; font-size:0.68rem; font-weight:900; text-transform:uppercase;">Ultimo report</div>
                    <div style="color:#FF9800; font-size:1.35rem; font-weight:950; margin-top:5px;">{slot_label}</div>
                </div>
                <div style="color:#64748B; font-size:0.72rem; font-family:'Roboto Mono', monospace; text-align:right;">{updated_at} | {provider}</div>
            </div>
        </div>
    """
    with st.container(height=680):
        st.markdown(header_html, unsafe_allow_html=True)
        st.markdown(str(latest_report.get("report", "")))


def render_terminal_global_news_styles():
    """Estilos compactos do feed Bloomberg quando reutilizado no Terminal Global."""
    st.markdown(
        """
        <style>
          .tg-bloomberg-feed .bb-news-feed {
            height: 680px; overflow-y: auto; background:#090d12;
            border:1px solid #263443; border-radius:7px;
          }
          .tg-bloomberg-feed .bb-feed-header {
            position:sticky; top:0; z-index:2; display:flex; justify-content:space-between;
            gap:8px; align-items:center; padding:7px 9px; background:#151f2a;
            border-bottom:1px solid #283544; color:#9aa6b2; font:700 .65rem Consolas,monospace;
            text-transform:uppercase; flex-wrap:wrap;
          }
          .tg-bloomberg-feed .bb-live-pill { color:#00FFA3; font-size:.6rem; }
          .tg-bloomberg-feed .bb-status-led { display:inline-block; width:7px; height:7px; border-radius:50%; background:#00FFA3; }
          .tg-bloomberg-feed .bb-news-card {
            position:relative; display:grid; grid-template-columns:5px 28px minmax(0,1fr) 18px;
            gap:7px; padding:8px 7px 7px 0; min-height:60px; background:#18222d;
            border-bottom:1px solid #0c1218; color:#d8dee7; font-family:Inter,'Segoe UI',Arial,sans-serif;
          }
          .tg-bloomberg-feed .bb-news-card.bb-featured { background:#1f3141; min-height:105px; }
          .tg-bloomberg-feed .bb-news-rail { width:5px; background:#34495e; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-high { background:#2a181b; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-critical { background:linear-gradient(90deg,#3a090b,#211216); }
          .tg-bloomberg-feed .bb-news-card.bb-impact-medium { background:#261f12; }
          .tg-bloomberg-feed .bb-news-card.bb-monitored { outline:1px solid rgba(37,214,220,.72); outline-offset:-1px; }
          .tg-bloomberg-feed .bb-news-card.bb-monitored .bb-news-rail { background:#19c9d2; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-critical .bb-news-rail,
          .tg-bloomberg-feed .bb-news-card.bb-impact-high .bb-news-rail { background:#ff2d20; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-medium .bb-news-rail { background:#ff9900; }
          .tg-bloomberg-feed .bb-news-icon {
            width:23px; height:23px; border-radius:50%; display:flex; align-items:center;
            justify-content:center; margin-top:3px; background:#18222d; border:2px solid #36d5f5;
            color:#d8f8ff; font-size:.56rem; font-weight:900;
          }
          .tg-bloomberg-feed .bb-news-title { color:#edf2f7; font-size:.79rem; font-weight:700; line-height:1.25; margin-bottom:3px; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-critical .bb-news-title { color:#ffeded; font-weight:900; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-high .bb-news-title { color:#ff6b5f; }
          .tg-bloomberg-feed .bb-news-card.bb-impact-medium .bb-news-title { color:#ffb24a; }
          .tg-bloomberg-feed .bb-news-summary { color:#d1d8e0; font-size:.72rem; line-height:1.35; margin-top:4px; }
          .tg-bloomberg-feed .bb-news-card:not(.bb-featured) .bb-news-summary { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
          .tg-bloomberg-feed .bb-news-meta { display:flex; flex-wrap:wrap; align-items:center; gap:4px; margin-top:5px; color:#9aa6b2; font-size:.62rem; line-height:1.2; }
          .tg-bloomberg-feed .bb-news-age { color:#cbd5e1; font-weight:700; }
          .tg-bloomberg-feed .bb-news-tag,
          .tg-bloomberg-feed .bb-impact-badge { display:inline-flex; align-items:center; border-radius:4px; padding:1px 5px; background:#303946; color:#b7c0ca; font-size:.58rem; line-height:1.4; }
          .tg-bloomberg-feed .bb-watch-badge { display:inline-flex; align-items:center; border:1px solid rgba(37,214,220,.55); border-radius:4px; padding:1px 5px; background:rgba(8,95,105,.38); color:#62f0ee; font-size:.58rem; font-weight:900; line-height:1.4; }
          .tg-bloomberg-feed .bb-impact-badge { font-weight:900; }
          .tg-bloomberg-feed .bb-impact-badge.critical { background:#ff2d20; color:#fff; }
          .tg-bloomberg-feed .bb-impact-badge.high { background:#4a1111; color:#ff6b5f; }
          .tg-bloomberg-feed .bb-impact-badge.medium { background:#3d2804; color:#ffb24a; }
          .tg-bloomberg-feed .bb-news-link { color:#aeb8c4 !important; text-decoration:none !important; align-self:end; justify-self:center; }
          .tg-bloomberg-feed .bb-news-close { position:absolute; top:3px; right:5px; color:#bac4ce; font-size:1rem; }
          .tg-bloomberg-feed .bb-status-footer { margin-top:8px; padding:7px 8px; background:#050505; border:1px solid #222; border-radius:4px; color:#94a3b8; font: .62rem Consolas,monospace; overflow-wrap:anywhere; }
          .tg-bloomberg-feed .bb-status-footer > div + div { margin-top:4px; }
          @media (max-width: 760px) { .tg-bloomberg-feed .bb-news-feed { height:560px; } }
        </style>
        """,
        unsafe_allow_html=True,
    )


def pagina_terminal_global():
    """Página de Terminal Global."""
    render_terminal_global_layout_css()
    st.markdown("<div id='tg-top'></div>", unsafe_allow_html=True)
    painel_topo_global()
    render_source_health_panel()
    render_di_brasil_regime_panel()
    render_terminal_global_currency_performance_chart()
    render_terminal_global_asset_performance_chart()
    curve_col, koyfin_col = st.columns([0.58, 0.42], gap="medium")
    with curve_col:
        render_yield_curve_regime_panel()
    with koyfin_col:
        render_koyfin_terminal_global_embed()
    secao_calendario_global_fragment()
    render_terminal_global_news_styles()
    report_col, news_col = st.columns([1, 1], gap="medium")
    with report_col:
        render_terminal_global_latest_report()
    with news_col:
        render_bloomberg_news_feed_fragment(compact=True)
    
    body_col = st.container()

    with body_col:
        st.markdown("---")
        st.markdown("<div id='tg-graficos'></div>", unsafe_allow_html=True)
    
        global_chart_assets = {
            "USA500": {"tv": "USA500", "yf": "^GSPC"},
            "UKOIL": {"tv": "UKOIL", "yf": "BZ=F"},
            "BRA50": {"tv": "BRA50", "yf": "^BVSP"},
            "BTCUSDT": {"tv": "BTCUSDT", "yf": "BTC-USD"},
            "S&P 500": {"tv": "USA500", "yf": "^GSPC"},
            "NASDAQ": {"tv": "ACTIVTRADES:USATEC", "yf": "^IXIC"},
            "USATEC": {"tv": "ACTIVTRADES:USATEC", "yf": "^IXIC"},
            "BRENT OIL": {"tv": "TVC:UKOIL", "yf": "BZ=F"},
            "WTI OIL": {"tv": "TVC:USOIL", "yf": "CL=F"},
            "GOLD": {"tv": "TVC:GOLD", "yf": "GC=F"},
            "BITCOIN": {"tv": "BINANCE:BTCUSDT", "yf": "BTC-USD"},
            "ETHUSDT": {"tv": "BINANCE:ETHUSDT", "yf": "ETH-USD"},
            "DXY (Dólar Index)": {"tv": "CAPITALCOM:DXY", "yf": "DX-Y.NYB"},
            "US02Y OTCB": {"tv": "OTCB:US02Y", "yf": "2YY=F"},
            "US10Y OTCB": {"tv": "OTCB:US10Y", "yf": "^TNX"},
            "US30Y OTCB": {"tv": "OTCB:US30Y", "yf": "^TYX"},
            "EWZ (Brazil ETF)": {"tv": "AMEX:EWZ", "yf": "EWZ"},
            "EEM (Emerging Markets)": {"tv": "AMEX:EEM", "yf": "EEM"},
        }
    
        chart_col_1, chart_col_2 = st.columns(2)
    
        with chart_col_1:
            st.markdown("#### 📈 Gráfico Global")
            col_sel, col_int = st.columns([2, 1])
            with col_sel:
                sym = st.selectbox("Ativo", list(global_chart_assets.keys()), index=0, key="global_sym")
            with col_int:
                interval = st.selectbox("Intervalo", ["5"], index=0, key="global_int")
            
            tv_html = f"""
            <div class="tradingview-widget-container" style="height: 480px; width: 100%;">
              <div id="tv_global" style="height: 100%; width: 100%;"></div>
              <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
              <script type="text/javascript">
              new TradingView.widget({{
                "autosize": true,
                "symbol": "{global_chart_assets[sym]['tv']}",
                "interval": "{interval}",
                "timezone": "America/Sao_Paulo",
                "theme": "dark",
                "style": "3",
                "locale": "br",
                "toolbar_bg": "#f1f3f6",
                "enable_publishing": false,
                "hide_top_toolbar": false,
                "hide_side_toolbar": false,
                "save_image": true,
                "hide_volume": true,
                "container_id": "tv_global",
                "studies": [
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Session" }}, "plots": {{ "VWAP": {{ "color": "#FFD166" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Week" }}, "plots": {{ "VWAP": {{ "color": "#06D6A0" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Month" }}, "plots": {{ "VWAP": {{ "color": "#118AB2" }} }} }}
                ]
              }});
              </script>
            </div>
            """
            components.html(tv_html, height=500)

        with chart_col_2:
            st.markdown("#### Grafico Global 2")
            col_sel_2, col_int_2 = st.columns([2, 1])
            with col_sel_2:
                sym_2 = st.selectbox("Ativo", list(global_chart_assets.keys()), index=1, key="global_sym_2")
            with col_int_2:
                interval_2 = st.selectbox("Intervalo", ["5"], index=0, key="global_int_2")

            tv_html_2 = f"""
            <div class="tradingview-widget-container" style="height: 480px; width: 100%;">
              <div id="tv_global_2" style="height: 100%; width: 100%;"></div>
              <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
              <script type="text/javascript">
              new TradingView.widget({{
                "autosize": true,
                "symbol": "{global_chart_assets[sym_2]['tv']}",
                "interval": "{interval_2}",
                "timezone": "America/Sao_Paulo",
                "theme": "dark",
                "style": "3",
                "locale": "br",
                "toolbar_bg": "#f1f3f6",
                "enable_publishing": false,
                "hide_top_toolbar": false,
                "hide_side_toolbar": false,
                "save_image": true,
                "hide_volume": true,
                "container_id": "tv_global_2",
                "studies": [
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Session" }}, "plots": {{ "VWAP": {{ "color": "#FFD166" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Week" }}, "plots": {{ "VWAP": {{ "color": "#06D6A0" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Month" }}, "plots": {{ "VWAP": {{ "color": "#118AB2" }} }} }}
                ]
              }});
              </script>
            </div>
            """
            components.html(tv_html_2, height=500)

        chart_col_3, chart_col_4 = st.columns(2)

        with chart_col_3:
            st.markdown("#### Grafico Global 3")
            col_sel_3, col_int_3 = st.columns([2, 1])
            with col_sel_3:
                sym_3 = st.selectbox("Ativo", list(global_chart_assets.keys()), index=2, key="global_sym_3")
            with col_int_3:
                interval_3 = st.selectbox("Intervalo", ["5"], index=0, key="global_int_3")

            tv_html_3 = f"""
            <div class="tradingview-widget-container" style="height: 480px; width: 100%;">
              <div id="tv_global_3" style="height: 100%; width: 100%;"></div>
              <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
              <script type="text/javascript">
              new TradingView.widget({{
                "autosize": true,
                "symbol": "{global_chart_assets[sym_3]['tv']}",
                "interval": "{interval_3}",
                "timezone": "America/Sao_Paulo",
                "theme": "dark",
                "style": "3",
                "locale": "br",
                "toolbar_bg": "#f1f3f6",
                "enable_publishing": false,
                "hide_top_toolbar": false,
                "hide_side_toolbar": false,
                "save_image": true,
                "hide_volume": true,
                "container_id": "tv_global_3",
                "studies": [
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Session" }}, "plots": {{ "VWAP": {{ "color": "#FFD166" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Week" }}, "plots": {{ "VWAP": {{ "color": "#06D6A0" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Month" }}, "plots": {{ "VWAP": {{ "color": "#118AB2" }} }} }}
                ]
              }});
              </script>
            </div>
            """
            components.html(tv_html_3, height=500)

        with chart_col_4:
            st.markdown("#### Grafico Global 4")
            col_sel_4, col_int_4 = st.columns([2, 1])
            with col_sel_4:
                sym_4 = st.selectbox("Ativo", list(global_chart_assets.keys()), index=3, key="global_sym_4")
            with col_int_4:
                interval_4 = st.selectbox("Intervalo", ["5"], index=0, key="global_int_4")

            tv_html_4 = f"""
            <div class="tradingview-widget-container" style="height: 480px; width: 100%;">
              <div id="tv_global_4" style="height: 100%; width: 100%;"></div>
              <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
              <script type="text/javascript">
              new TradingView.widget({{
                "autosize": true,
                "symbol": "{global_chart_assets[sym_4]['tv']}",
                "interval": "{interval_4}",
                "timezone": "America/Sao_Paulo",
                "theme": "dark",
                "style": "3",
                "locale": "br",
                "toolbar_bg": "#f1f3f6",
                "enable_publishing": false,
                "hide_top_toolbar": false,
                "hide_side_toolbar": false,
                "save_image": true,
                "hide_volume": true,
                "container_id": "tv_global_4",
                "studies": [
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Session" }}, "plots": {{ "VWAP": {{ "color": "#FFD166" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Week" }}, "plots": {{ "VWAP": {{ "color": "#06D6A0" }} }} }},
                  {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Month" }}, "plots": {{ "VWAP": {{ "color": "#118AB2" }} }} }}
                ]
              }});
              </script>
            </div>
            """
            components.html(tv_html_4, height=500)

        render_terminal_global_macro_class_comparatives()
        render_global_momentum_screener()

        with st.container():
            st.markdown("#### 🤖 Analista Técnico IA")
            st.info(f"Análise baseada no histórico diário (OHLC) de {sym}.")
            if st.button("Gerar Análise Técnica (IA)", use_container_width=True):
                with st.spinner("Lendo o gráfico via IA..."):
                    import sys
                    exec_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'execution'))
                    if exec_path not in sys.path:
                        sys.path.append(exec_path)
                    from tech_analyst import get_technical_analysis
                
                    yf_ticker = global_chart_assets[sym]['yf']
                    insight = get_technical_analysis(sym, yf_ticker)
                
                    st.session_state[f'tech_insight_{sym}'] = insight
                
            if f'tech_insight_{sym}' in st.session_state:
                insight_text = st.session_state[f'tech_insight_{sym}']
                if "Erro" in insight_text or "429" in insight_text:
                    border_color = "#FF4B4B"
                    if "quota" in insight_text.lower() or "429" in insight_text:
                        insight_text = "⚠️ Limite de requisições da IA (Quota Exceeded) atingido. Tente novamente em alguns minutos."
                else:
                    border_color = "#00FFA3"
                
                st.markdown(f"""
                    <div style="background: #111; border: 1px solid #333; padding: 15px; border-radius: 8px; border-left: 5px solid {border_color}; font-size: 0.85rem; color: #E0E0E0; max-height: 380px; overflow-y: auto;">
                        {insight_text.replace(chr(10), '<br>')}
                    </div>
                """, unsafe_allow_html=True)

        st.markdown("---")
        render_b3_settlements_section()
            
@st.fragment(run_every=5)
def sidebar_mercados():
    global_data = get_global_markets_data()
    if st.button(
        "Atualizar cotações",
        icon=":material/refresh:",
        use_container_width=True,
        key="sidebar_quotes_manual_refresh",
    ):
        started = _market_quote_refresh_coordinator.request_if_stale(
            _global_market_payload_age_seconds(global_data),
            _refresh_global_market_snapshot,
            cooldown_seconds=30,
            force=True,
        )
        refresh_status = _market_quote_refresh_coordinator.status()
        if started:
            st.session_state["sidebar_quotes_manual_attempt"] = refresh_status["last_attempt"]
        elif refresh_status["running"]:
            st.session_state["sidebar_quotes_manual_attempt"] = refresh_status["last_attempt"]
        elif time.monotonic() - refresh_status["last_attempt"] < 30:
            st.info("Aguarde alguns segundos antes de solicitar outra atualização.")
        else:
            st.error("Não foi possível iniciar a coleta manual.")

    manual_attempt = st.session_state.get("sidebar_quotes_manual_attempt")
    if manual_attempt is not None:
        refresh_status = _market_quote_refresh_coordinator.status()
        if refresh_status["last_attempt"] >= manual_attempt and refresh_status["running"]:
            st.caption("Atualizando cotações nos provedores...")
        elif refresh_status["last_success"] is not None and refresh_status["last_success"] >= manual_attempt:
            st.success("Snapshot atualizado. Os dados podem ter atraso conforme cada provedor.")
            st.session_state.pop("sidebar_quotes_manual_attempt", None)
        elif refresh_status["last_error"] and refresh_status["last_attempt"] >= manual_attempt:
            st.error(f"Falha ao atualizar cotações: {refresh_status['last_error']}")
            st.session_state.pop("sidebar_quotes_manual_attempt", None)

    if not global_data:
        st.info("Carregando mercados...")
        return
    
    # Suporte tanto para o formato antigo quanto para o novo
    realtime_meta = {}
    if "categories" in global_data:
        categories = global_data["categories"]
        metadata = global_data.get("metadata", {})
        last_upd = metadata.get("last_updated", "---")
        realtime_meta = metadata.get("realtime_overlay") or {}
    else:
        categories = global_data
        last_upd = "---"

    try:
        from execution.fetch_di_futuro import contracts_for_sidebar

        di_rows = contracts_for_sidebar(fetch_di_futuro_cached_for_ui())
        if di_rows:
            categories = dict(categories)
            categories["🇧🇷 DI FUTURO"] = di_rows
    except Exception as exc:
        print(f"[WARN] Curva completa de DI indisponível no painel lateral: {exc}")

    def remember_sidebar_quotes(category_map):
        now_ts = time.time()
        history = st.session_state.setdefault("sidebar_quote_history", {})
        cutoff = now_ts - (30 * 60)
        for assets in category_map.values():
            if not isinstance(assets, list):
                continue
            for item in assets:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                try:
                    price = float(item.get("price", 0))
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                points = [(ts, px) for ts, px in history.get(name, []) if ts >= cutoff]
                if not points or abs(points[-1][0] - now_ts) >= 20:
                    points.append((now_ts, price))
                history[name] = points[-80:]

    def quote_5m_momentum(name, current_price, direct_change_5m=None):
        try:
            if direct_change_5m is not None:
                pct = float(direct_change_5m)
                if abs(pct) < 0.01:
                    return ("5m 0.00%", "#94A3B8", "")
                arrow = "&#9650;" if pct > 0 else "&#9660;"
                color = "#00FFA3" if pct > 0 else "#FF4B4B"
                accel_label = "FORTE" if abs(pct) >= 0.35 else ("ACELERA" if abs(pct) >= 0.12 else "")
                return (f"{arrow} 5m {pct:+.2f}%", color, accel_label)
        except (TypeError, ValueError):
            pass

        points = st.session_state.get("sidebar_quote_history", {}).get(str(name), [])
        if not points:
            return ("5m ...", "#64748B", "")
        target_ts = time.time() - (5 * 60)
        older_points = [(ts, px) for ts, px in points if ts <= target_ts]
        if not older_points:
            return ("5m ...", "#64748B", "")
        ref_ts, ref_price = min(older_points, key=lambda point: abs(point[0] - target_ts))
        if ref_price <= 0:
            return ("5m ...", "#64748B", "")
        pct = ((current_price - ref_price) / ref_price) * 100
        if abs(pct) < 0.01:
            return ("5m 0.00%", "#94A3B8", "")
        arrow = "&#9650;" if pct > 0 else "&#9660;"
        color = "#00FFA3" if pct > 0 else "#FF4B4B"
        accel_label = ""
        if abs(pct) >= 0.35:
            accel_label = "FORTE"
        elif abs(pct) >= 0.12:
            accel_label = "ACELERA"
        return (f"{arrow} 5m {pct:+.2f}%", color, accel_label)

    remember_sidebar_quotes(categories)
    quote_flash_states = st.session_state.setdefault("global_quote_flash_states", {})
    quote_flash_now = time.monotonic()

    def sidebar_symbol(item):
        name = str(item.get("name") or "").strip()
        symbol = str(item.get("symbol") or "").strip()
        display_symbol = str(item.get("display_symbol") or "").strip()
        if display_symbol:
            return display_symbol
        aliases = {
            "IBOV": "IBOV",
            "S&P 500": "SPX",
            "NASDAQ": "NASDAQ",
            "DOW JONES": "DOW",
            "RUSSELL 2000": "RUSSELL",
            "NIKKEI 225": "NIKKEI",
            "EURO STOXX 50": "STOXX50",
            "DAX": "DAX",
            "FTSE 100": "FTSE",
            "VIX": "VIX",
            "DXY (Dólar Index)": "DXY",
            "USDBRL (Comercial)": "USDBRL",
            "BRLUSD": "BRLUSD",
            "6L (Real CME)": "6L",
            "EURUSD": "EURUSD",
            "GBPUSD": "GBPUSD",
            "USDJPY": "USDJPY",
            "AUDUSD": "AUDUSD",
            "USDCAD": "USDCAD",
            "USDCHF": "USDCHF",
            "US 02Y (Yield)": "US02Y",
            "US 03M (Yield)": "US03M",
            "US 05Y (Yield)": "US05Y",
            "US 10Y (Yield)": "US10Y",
            "US 30Y (Yield)": "US30Y",
            "BRENT OIL": "UKOIL",
            "WTI OIL": "USOIL",
            "NATURAL GAS": "NATGAS",
            "COPPER": "COPPER",
            "GOLD": "GOLD",
            "SILVER": "SILVER",
            "PLATINUM": "PLATINUM",
            "PALLADIUM": "PALLADIUM",
            "BITCOIN": "BTC",
            "ETHEREUM": "ETH",
            "SOLANA": "SOL",
            "BDORY (ADR)": "BDORY",
            "EWZS (Brazil Small Cap ETF)": "EWZS",
        }
        if name in aliases:
            return aliases[name]
        if symbol.startswith("DI1"):
            return symbol
        if " (" in name:
            compact_name = name.split(" (", 1)[0].strip()
            if compact_name and len(compact_name) <= 10:
                return compact_name
        compact_symbol = symbol.replace("^", "").replace("=F", "").replace("=X", "")
        compact_symbol = compact_symbol.replace("-USD", "").replace(".SA", "")
        return compact_symbol or name or "---"

    snapshot_age = _global_market_payload_age_seconds(global_data)
    if snapshot_age is not None and snapshot_age > 15 * 60:
        age_minutes = int(snapshot_age // 60)
        age_text = f"{age_minutes // 60}h {age_minutes % 60}min" if age_minutes >= 60 else f"{age_minutes}min"
        refresh_status = _market_quote_refresh_coordinator.status()
        if refresh_status["running"]:
            recovery_text = " · ATUALIZANDO"
            update_color = "#FF9F43"
        elif refresh_status["last_error"]:
            recovery_text = " · FALHA NA COLETA"
            update_color = "#FF5C70"
        else:
            recovery_text = " · AGUARDANDO RECUPERAÇÃO"
            update_color = "#FF9F43"
        freshness_text = f" · ATRASADO {age_text}{recovery_text}"
    else:
        update_color = "#64748B"
        freshness_text = ""
    live_count = int(realtime_meta.get("quotes_updated") or 0)
    update_label = f"ATUALIZADO {last_upd}{freshness_text}"
    if live_count:
        update_color = "#00E5A8"
        live_clock = ""
        try:
            live_dt = datetime.fromisoformat(str(realtime_meta.get("updated_at") or "").replace("Z", "+00:00"))
            live_clock = live_dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M:%S")
        except (TypeError, ValueError):
            pass
        max_tick_age = int(realtime_meta.get("max_tick_age_seconds") or 0)
        update_label = f"AO VIVO {live_clock} · {live_count} ativos · janela de tick ≤{max_tick_age}s"
    elif realtime_meta:
        ws_connections = int(realtime_meta.get("connections_connected") or 0)
        ws_ticks = int(realtime_meta.get("connections_with_recent_ticks") or 0)
        if ws_ticks:
            realtime_state = f"WebSocket ativo ({ws_ticks} conexões com ticks), mas sem cotação mapeada recente"
        elif ws_connections:
            realtime_state = f"WebSocket conectado ({ws_connections} conexões), aguardando ticks"
        else:
            connection_error = str(realtime_meta.get("connection_error") or "")
            realtime_state = "WebSocket reconectando" + (f": {connection_error}" if connection_error else "")
        update_color = "#FF9F43"
        update_label = f"SEM COTAÇÃO AO VIVO · snapshot {last_upd} · {realtime_state}"
    st.markdown(
        f"<div style='text-align:right; font-size:0.62rem; color:{update_color}; margin-bottom:6px;'>{html.escape(update_label)}</div>",
        unsafe_allow_html=True,
    )

    def sidebar_category_order(category_name):
        normalized = str(category_name).upper()
        if "TREASUR" in normalized:
            return 0
        if "DI FUTURO" in normalized:
            return 1
        return 2

    ordered_categories = sorted(categories.items(), key=lambda kv: sidebar_category_order(kv[0]))
    table_parts = [
        """
        <style>
        .sidebar-quotes { width:100%; border:1px solid #1E293B; border-radius:4px; overflow:hidden; background:#080D14; }
        .sidebar-quote-grid { display:grid; grid-template-columns:minmax(0, 1.12fr) minmax(58px, .82fr) minmax(50px, .66fr) minmax(50px, .66fr); align-items:center; column-gap:5px; }
        .sidebar-quote-header { padding:7px 7px; background:#0F1722; border-bottom:1px solid #263244; color:#94A3B8; font-size:.70rem; font-weight:800; }
        .sidebar-quote-category { padding:8px 7px 5px; border-top:1px solid #1E293B; color:#F59E0B; font-size:.69rem; font-weight:900; text-transform:uppercase; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
        .sidebar-quote-category.first { border-top:0; }
        .sidebar-quote-row { min-height:31px; padding:5px 7px; border-top:1px solid #121B28; font-variant-numeric:tabular-nums; }
        .sidebar-quote-row.flash-up { animation: sidebar-quote-up .9s ease-out 2; }
        .sidebar-quote-row.flash-down { animation: sidebar-quote-down .9s ease-out 2; }
        .sidebar-quote-row.flash-up .sidebar-quote-price { animation: sidebar-price-up .9s ease-out 2; }
        .sidebar-quote-row.flash-down .sidebar-quote-price { animation: sidebar-price-down .9s ease-out 2; }
        .sidebar-quote-row.live-up { animation: sidebar-quote-up 1.4s ease-in-out infinite; }
        .sidebar-quote-row.live-down { animation: sidebar-quote-down 1.4s ease-in-out infinite; }
        .sidebar-quote-row.live-up .sidebar-quote-price { animation: sidebar-price-up 1.4s ease-in-out infinite; }
        .sidebar-quote-row.live-down .sidebar-quote-price { animation: sidebar-price-down 1.4s ease-in-out infinite; }
        @keyframes sidebar-quote-up { 0%,100% { background:transparent; } 35%,70% { background:rgba(0,229,168,.16); } }
        @keyframes sidebar-quote-down { 0%,100% { background:transparent; } 35%,70% { background:rgba(255,92,112,.16); } }
        @keyframes sidebar-price-up { 0%,100% { color:#F8FAFC; } 35%,70% { color:#00E5A8; } }
        @keyframes sidebar-price-down { 0%,100% { color:#F8FAFC; } 35%,70% { color:#FF5C70; } }
        @media (prefers-reduced-motion: reduce) { .sidebar-quote-row.flash-up, .sidebar-quote-row.flash-down, .sidebar-quote-row.flash-up .sidebar-quote-price, .sidebar-quote-row.flash-down .sidebar-quote-price, .sidebar-quote-row.live-up, .sidebar-quote-row.live-down, .sidebar-quote-row.live-up .sidebar-quote-price, .sidebar-quote-row.live-down .sidebar-quote-price { animation:none; } }
        .sidebar-quote-symbol { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:#D7E0EC; font-size:.76rem; font-weight:850; }
        .sidebar-quote-source { display:inline-block; margin-left:4px; padding:1px 3px; border-radius:2px; font-size:.48rem; line-height:1.2; font-weight:900; vertical-align:1px; color:#9AA6B2; background:#1A222D; }
        .sidebar-quote-source.ws { color:#00E5A8; background:rgba(0,229,168,.10); }
        .sidebar-quote-source.pending { color:#F5B942; background:rgba(245,185,66,.10); }
        .sidebar-quote-source.stale { color:#FFB86B; background:rgba(255,184,107,.12); }
        .sidebar-quote-price { text-align:right; white-space:nowrap; color:#F8FAFC; font-size:.76rem; font-weight:850; }
        .sidebar-quote-change { text-align:right; white-space:nowrap; font-size:.70rem; font-weight:900; }
        .sidebar-quote-extended { text-align:right; white-space:nowrap; font-size:.70rem; font-weight:900; }
        </style>
        <div class="sidebar-quotes">
          <div class="sidebar-quote-grid sidebar-quote-header">
            <span>Símbolo</span><span style="text-align:right;">Preço</span><span style="text-align:right;">Var%</span><span style="text-align:right;">Pré/Pós</span>
          </div>
        """
    ]
    first_category = True
    for cat_name, assets in ordered_categories:
        category_class = " first" if first_category else ""
        first_category = False
        table_parts.append(
            f'<div class="sidebar-quote-category{category_class}" title="{html.escape(str(cat_name))}">{html.escape(str(cat_name))}</div>'
        )
        for item in assets:
            if not isinstance(item, dict): continue
            change_val = item.get('change', 0)
            if not isinstance(change_val, (int, float)):
                try: change_val = float(change_val)
                except (ValueError, TypeError): change_val = 0.0

            price_val = item.get('price', 0)
            pending_quote = bool(item.get("realtime_pending")) and item.get("price") is None
            if not isinstance(price_val, (int, float)):
                try: price_val = float(price_val)
                except (ValueError, TypeError): price_val = 0.0

            quote_key = str(item.get("symbol") or item.get("name") or "")
            previous_quote = quote_flash_states.get(quote_key, {})
            previous_price = previous_quote.get("price")
            flash_direction = previous_quote.get("direction", "")
            flash_until = float(previous_quote.get("until") or 0)
            if isinstance(previous_price, (int, float)) and price_val > 0:
                threshold = max(abs(previous_price) * 1e-7, 1e-8)
                difference = price_val - previous_price
                if abs(difference) > threshold:
                    flash_direction = "up" if difference > 0 else "down"
                    flash_until = quote_flash_now + 1.8
            quote_flash_states[quote_key] = {
                "price": price_val,
                "direction": flash_direction,
                "until": flash_until,
            }
            pulse_class = f" flash-{flash_direction}" if quote_flash_now < flash_until else ""

            is_rate = "TREASUR" in str(cat_name).upper() or "DI FUTURO" in str(cat_name).upper()
            if pending_quote:
                price_fmt = "—"
            elif is_rate:
                price_fmt = f"{price_val:.3f}%".replace(".", ",")
            elif abs(price_val) < 10:
                price_fmt = f"{price_val:.4f}".replace(".", ",")
            else:
                price_fmt = f"{price_val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

            displayed_change = change_val
            change_fmt = "—" if pending_quote else f"{displayed_change:+.2f}%".replace(".", ",")
            color = "#64748B" if pending_quote else ("#00E5A8" if displayed_change > 0 else ("#FF5C70" if displayed_change < 0 else "#94A3B8"))
            try:
                tick_age = float(item.get("age_seconds"))
            except (TypeError, ValueError):
                tick_age = float("inf")
            live_tick = bool(item.get("is_realtime")) and tick_age <= 20
            if live_tick:
                pulse_class = " live-up" if displayed_change >= 0 else " live-down"

            extended_change = item.get("extended_change")
            market_state = str(item.get("market_state") or "")
            try:
                extended_value = float(extended_change) if extended_change is not None else None
            except (TypeError, ValueError):
                extended_value = None
            if market_state in {"PRE", "POST"} and extended_value is not None:
                extended_fmt = f"{extended_value:+.2f}%".replace(".", ",")
                extended_color = "#00E5A8" if extended_value > 0 else ("#FF5C70" if extended_value < 0 else "#94A3B8")
            else:
                extended_fmt = "—"
                extended_color = "#64748B"

            item_name = html.escape(str(item.get('name', '---')))
            source_details = [
                str(item.get("source") or ""),
                str(item.get("source_symbol") or ""),
                str(item.get("market_type") or ""),
                str(item.get("change_basis") or ""),
                str(item.get("mapping_note") or ""),
            ]
            is_di_quote = "DI FUTURO" in str(cat_name).upper()
            try:
                quote_age = float(item.get("age_seconds"))
            except (TypeError, ValueError):
                quote_age = None
            if is_di_quote:
                last_trade = item.get("last_trade") or item.get("source_timestamp")
                if last_trade:
                    source_details.append(f"Último negócio: {last_trade}")
                if quote_age is not None and math.isfinite(quote_age):
                    age_minutes = max(0, int(quote_age // 60))
                    age_label = f"{age_minutes // 60}h {age_minutes % 60}min" if age_minutes >= 60 else f"{age_minutes}min"
                    source_details.append(f"idade: {age_label}")
            item_source = html.escape(" | ".join(value for value in source_details if value))
            if item.get("realtime_pending_instrument"):
                item_source += html.escape(f" | WS aguardando: {item['realtime_pending_instrument']}")
            symbol_label = html.escape(sidebar_symbol(item))
            source_name = str(item.get("source") or "")
            source_short = "WS" if live_tick else "WS…" if pending_quote or item.get("realtime_pending") else (
                "YF" if "yahoo" in source_name.lower()
                else "TV" if "tradingview" in source_name.lower()
                else "FRED" if "fred" in source_name.lower()
                else "LSE" if "london" in source_name.lower()
                else "REST" if source_name else "SNAP"
            )
            source_class = "ws" if live_tick else "pending" if pending_quote or item.get("realtime_pending") else "rest"
            if is_di_quote and quote_age is not None and math.isfinite(quote_age) and quote_age > 30 * 60:
                source_short = "ATR"
                source_class = "stale"
            source_marker = (
                f'<span class="sidebar-quote-source {source_class}" title="Fonte: {html.escape(source_name or "snapshot", quote=True)}">{source_short}</span>'
            )
            table_parts.append(
                f'<div class="sidebar-quote-grid sidebar-quote-row{pulse_class}" '
                f'title="{item_name} | {item_source}">'
                f'<span class="sidebar-quote-symbol">{symbol_label}{source_marker}</span>'
                f'<span class="sidebar-quote-price">{price_fmt}</span>'
                f'<span class="sidebar-quote-change" style="color:{color};">{change_fmt}</span>'
                f'<span class="sidebar-quote-extended" style="color:{extended_color};">{extended_fmt}</span>'
                '</div>'
            )
    table_parts.append("</div>")
    st.markdown("".join(table_parts), unsafe_allow_html=True)


@st.fragment(run_every=3600)
def sidebar_calendario():
    calendar_data = get_calendar_data()
    if not calendar_data: 
        st.info("Carregando calendário...")
        return
    
    # 1. Seletor de Dia (Filtro Semanal)
    try:
        dates = sorted(list(set([e.get('date', '') for e in calendar_data if e.get('date')])))
        if not dates:
            st.warning("Nenhuma data disponível no calendário.")
            return
            
        today_str = datetime.now().strftime("%Y-%m-%d")
        default_idx = dates.index(today_str) if today_str in dates else 0
        selected_date = st.selectbox("📅 Selecione o Dia", dates, index=default_idx)
    except Exception as e:
        st.error(f"Erro ao processar datas do calendário: {e}")
        return

    
    st.markdown("---")
    
    # 2. Filtragem e Exibição
    filtered_events = [e for e in calendar_data if e['date'] == selected_date]
    
    if not filtered_events:
        st.write("Nenhum evento importante para este dia.")
        return

    for event in filtered_events:
        impact_color = "#FF4B4B" if event['impact'] == "HIGH" else ("#FF9800" if event['impact'] == "MEDIUM" else "#888")
        
        actual = event.get('actual', '---')
        forecast = event.get('forecast', '---')
        
        # Design do Evento
        st.markdown(f"""
            <div style='border-bottom:1px solid #222; padding:10px 0;'>
                <div style='display:flex; justify-content:space-between; align-items:center;'>
                    <span style='font-size:0.7rem; color:#888;'>{event['time']} | {event['currency']}</span>
                    <span style='font-size:0.65rem; background:#1a1a1a; padding:2px 6px; border-radius:10px; color:{impact_color}; border:1px solid {impact_color}44;'>{event['impact']} | {event.get('bull_count', 1)} touro(s)</span>
                </div>
                <div style='font-size:0.85rem; font-weight:bold; margin:4px 0;'>{event['icon']} {event['event']}</div>
                <div style='display:flex; gap:15px; margin-top:5px;'>
                    <div style='font-size:0.7rem;'>
                        <span style='color:#666;'>PREV:</span> <b style='color:#DDD;'>{forecast}</b>
                    </div>
                    <div style='font-size:0.7rem;'>
                        <span style='color:#666;'>ATUAL:</span> <b style='color:#FFF;'>{actual}</b>
                    </div>
                </div>
            </div>
        """, unsafe_allow_html=True)

@st.fragment(run_every=1800)
def secao_calendario_global_fragment():
    """Calendario economico compacto dentro do Terminal Global."""
    calendar_data = get_calendar_data() or []

    now_br = datetime.now(ZoneInfo("America/Sao_Paulo"))
    today_str = now_br.strftime("%Y-%m-%d")
    selected_currencies = ["USD", "BRL", "EUR", "GBP", "JPY", "CNY", "CAD", "AUD", "NZD", "CHF"]
    impact_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "HOLIDAY": 3}

    events = [
        event for event in calendar_data
        if event.get("date") == today_str and event.get("currency") in selected_currencies
    ]
    events.sort(key=lambda item: (item.get("time", "99:99"), impact_rank.get(item.get("impact", ""), 9)))

    st.markdown("---")
    st.markdown("<div id='tg-calendario'></div>", unsafe_allow_html=True)
    st.markdown("#### Calendario Economico")
    source_label = next((event.get("source") for event in events if event.get("source")), "Supabase")
    st.caption(f"Eventos de hoje ({today_str}) | Horario de Brasilia | Foco IA: proximos eventos EUA/USD e Brasil/BRL | Fonte: {source_label}")

    def event_datetime(event):
        try:
            return datetime.strptime(
                f"{event.get('date')} {event.get('time')}",
                "%Y-%m-%d %H:%M",
            ).replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        except Exception:
            return None

    upcoming_events = []
    next_event = None
    for event in events:
        event_dt = event_datetime(event)
        if event_dt and event_dt >= now_br:
            upcoming_events.append(event)

    if upcoming_events:
        next_event = upcoming_events[0]

    investing_events = [event for event in events if event.get("source") == "Investing.com"]
    analysis_pool = investing_events if investing_events else events
    macro_global_data = get_global_markets_data()

    def has_actual(event):
        return str(event.get("actual", "---")).strip() not in ["", "---", "-"]

    def has_projection(event):
        return (
            str(event.get("actual", "---")).strip() in ["", "---", "-"]
            and str(event.get("forecast", "---")).strip() not in ["", "---", "-"]
            and str(event.get("previous", "---")).strip() not in ["", "---", "-"]
        )

    def is_us_or_brl_event(event):
        currency = str(event.get("currency", "")).upper()
        text = f"{event.get('event', '')} {event.get('country', '')}".lower()
        br_terms = ["brasil", "brazil", "brl", "bcb", "copom", "selic", "ipca", "igp", "real", "fiscal"]
        us_terms = ["fed", "fomc", "powell", "treasury", "payroll", "jobless", "jolts", "pce", "cpi", "ppi", "ism", "pmi"]
        return currency in {"USD", "BRL"} or any(term in text for term in br_terms + us_terms)

    def macro_focus_rank(event):
        currency = str(event.get("currency", "")).upper()
        text = f"{event.get('event', '')} {event.get('country', '')}".lower()
        if currency == "USD":
            region_rank = 0
        elif currency == "BRL" or any(term in text for term in ["brasil", "brazil", "bcb", "copom", "selic", "ipca", "real"]):
            region_rank = 1
        elif is_us_or_brl_event(event):
            region_rank = 2
        else:
            region_rank = 5
        event_dt = event_datetime(event)
        minutes_until = int((event_dt - now_br).total_seconds() // 60) if event_dt else 9999
        bull_rank = -int(event.get("bull_count", 0) or 0)
        return (region_rank, impact_rank.get(event.get("impact", ""), 9), bull_rank, max(minutes_until, 0), event.get("time", "99:99"))

    released_investing_events = [event for event in analysis_pool if has_actual(event)]
    upcoming_analyzable_events = [
        event for event in upcoming_events
        if event in analysis_pool and (has_projection(event) or has_actual(event))
    ]
    focused_upcoming_events = sorted([event for event in upcoming_events if is_us_or_brl_event(event)], key=macro_focus_rank)
    focused_upcoming_analyzable_events = sorted([event for event in upcoming_analyzable_events if is_us_or_brl_event(event)], key=macro_focus_rank)
    focused_released_events = [event for event in released_investing_events if is_us_or_brl_event(event)]
    display_upcoming_events = focused_upcoming_events if focused_upcoming_events else upcoming_events
    analysis_event = (
        focused_upcoming_analyzable_events[0]
        if focused_upcoming_analyzable_events
        else (
            upcoming_analyzable_events[0]
            if upcoming_analyzable_events
            else (focused_released_events[-1] if focused_released_events else (released_investing_events[-1] if released_investing_events else next_event))
        )
    )

    analysis_col, widget_col = st.columns([1.05, 1], gap="large")

    with analysis_col:
            if not events:
                st.info("Calendario economico temporariamente sem eventos carregados. O widget Investing continua disponivel ao lado.")
                st.markdown(
                    """
                    <div style="border:1px solid #334155; border-left:5px solid #64748B; border-radius:8px; padding:16px 18px; margin:10px 0 16px 0; background:#0b1220;">
                        <div style="font-size:0.72rem; color:#94A3B8; font-weight:800; text-transform:uppercase;">IA Macro TTS</div>
                        <div style="font-size:1rem; color:#F8FAFC; font-weight:900; margin-top:6px;">Aguardando dados do calendario</div>
                        <div style="font-size:0.88rem; color:#CBD5E1; margin-top:8px; line-height:1.5;">Assim que Supabase, Investing ou cache local retornar eventos do dia, a leitura macro volta a analisar surpresa, juros, inflacao, DXY, petroleo e indices americanos.</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

            next_event_key = None
            if next_event or analysis_event:
                if display_upcoming_events:
                    display_next_event = display_upcoming_events[0]
                    next_event_key = (
                        display_next_event.get("date"),
                        display_next_event.get("time"),
                        display_next_event.get("currency"),
                        display_next_event.get("event"),
                    )
                    top_impact = display_next_event.get("impact", "")
                    top_impact_color = "#FF4B4B" if top_impact == "HIGH" else ("#FF9800" if top_impact == "MEDIUM" else "#888")
                    upcoming_rows = []
                    for idx, event in enumerate(display_upcoming_events[:3], start=1):
                        impact = event.get("impact", "")
                        impact_color = "#FF4B4B" if impact == "HIGH" else ("#FF9800" if impact == "MEDIUM" else "#888")
                        border_top = "border-top:1px solid #242b36;" if idx > 1 else ""
                        focus_badge = "FOCO USD/BRL" if is_us_or_brl_event(event) else "GLOBAL"
                        upcoming_rows.append(
                            f"<div style='{border_top} padding:{'10px' if idx > 1 else '0'} 0 0 0; margin-top:{'10px' if idx > 1 else '0'};'>"
                            f"<div style='display:flex; justify-content:space-between; gap:18px; align-items:center; flex-wrap:wrap;'>"
                            f"<div style='font-size:0.72rem; color:#888; font-weight:800; text-transform:uppercase;'>Proximo evento #{idx} | {focus_badge}</div>"
                            f"<div style='color:{impact_color}; font-weight:900; font-size:0.84rem;'>{impact or '---'} | {event.get('bull_count', 1)} touro(s)</div>"
                            f"</div>"
                            f"<div style='font-size:1rem; font-weight:800; color:#FFF; margin-top:4px;'>{event.get('time', '---')} | {event.get('currency', '---')} | {event.get('event', '---')}</div>"
                            f"<div style='font-size:0.78rem; color:#AAA; margin-top:6px;'>Atual: <b style='color:#FFF;'>{event.get('actual', '---') or '---'}</b> &nbsp;|&nbsp; Projecao: <b>{event.get('forecast', '---') or '---'}</b> &nbsp;|&nbsp; Anterior: <b>{event.get('previous', '---') or '---'}</b></div>"
                            f"</div>"
                        )
                    st.markdown(
                        f"<div style='border:1px solid {top_impact_color}; border-left:5px solid {top_impact_color}; border-radius:8px; padding:12px 14px; margin:10px 0 14px 0; background:#111;'>{''.join(upcoming_rows)}</div>",
                        unsafe_allow_html=True,
                    )

                st.markdown("<div id='tg-ia-macro'></div>", unsafe_allow_html=True)
                try:
                    from execution.macro_calendar_ai import interpret_event
                    if not analysis_event:
                        st.info("IA Macro TTS aguardando evento com Atual, Projecao ou Anterior para analisar.")
                        macro_ai = None
                    else:
                        macro_ai = interpret_event(analysis_event, macro_global_data)
                    if not macro_ai:
                        raise StopIteration
                    score = macro_ai.get("risk_score", 0)
                    effect_color = "#00FFA3" if score > 20 else ("#FF4B4B" if score < -20 else "#FF9800")
                    impacts = macro_ai.get("asset_impacts", {})
                    impacts_html = "".join(
                        f"<span style='display:inline-block; border:1px solid #334155; background:#111827; border-radius:6px; padding:5px 9px; margin:4px 6px 0 0; color:#CBD5E1; font-size:0.78rem;'>{asset}: <b style='color:#FFF;'>{bias}</b></span>"
                        for asset, bias in impacts.items()
                    )
                    if macro_ai.get("status") == "Projecao analisada":
                        panel_label = "Projecao do proximo evento"
                    else:
                        panel_label = "Ultimo dado divulgado analisado" if analysis_event in released_investing_events else "Proximo evento aguardando divulgacao"
                    actual = analysis_event.get("actual", "---") or "---"
                    forecast = analysis_event.get("forecast", "---") or "---"
                    previous = analysis_event.get("previous", "---") or "---"
                    st.markdown(
                        f"""
                        <div style="border:1px solid #334155; border-left:5px solid {effect_color}; border-radius:8px; padding:18px 20px; margin:0 0 16px 0; background:#0b1220;">
                            <div style="display:flex; justify-content:space-between; gap:16px; align-items:flex-start; flex-wrap:wrap;">
                                <div>
                                    <div style="font-size:0.72rem; color:#94A3B8; font-weight:800; text-transform:uppercase;">IA Macro TTS - foco EUA/BRL + intermercados</div>
                                    <div style="font-size:0.74rem; color:#64748B; margin-top:6px; text-transform:uppercase;">{panel_label}</div>
                                    <div style="font-size:1.15rem; color:#FFF; font-weight:900; margin-top:4px;">{analysis_event.get('time', '---')} | {analysis_event.get('currency', '---')} | {analysis_event.get('event', '---')}</div>
                                </div>
                                <div style="text-align:right;">
                                    <div style="font-size:0.72rem; color:#94A3B8; font-weight:700;">Efeito da surpresa</div>
                                    <div style="font-size:1.35rem; color:{effect_color}; font-weight:900; line-height:1.15; margin-top:4px;">{macro_ai.get('risk_classification', 'Neutro')}</div>
                                </div>
                            </div>
                            <div style="display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:10px; margin-top:16px;">
                                <div style="background:#111827; border:1px solid #1F2937; border-radius:8px; padding:10px;"><span style="color:#94A3B8; font-size:0.78rem;">Atual</span><br><b style="font-size:1rem;">{actual}</b></div>
                                <div style="background:#111827; border:1px solid #1F2937; border-radius:8px; padding:10px;"><span style="color:#94A3B8; font-size:0.78rem;">Projecao</span><br><b style="font-size:1rem;">{forecast}</b></div>
                                <div style="background:#111827; border:1px solid #1F2937; border-radius:8px; padding:10px;"><span style="color:#94A3B8; font-size:0.78rem;">Anterior</span><br><b style="font-size:1rem;">{previous}</b></div>
                                <div style="background:#111827; border:1px solid #1F2937; border-radius:8px; padding:10px;"><span style="color:#94A3B8; font-size:0.78rem;">Surpresa</span><br><b style="font-size:1rem;">{macro_ai.get('surprise_label', '---')}</b></div>
                            </div>
                            <div style="display:grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap:10px; margin-top:10px;">
                                <div><span style="color:#64748B;">Status</span><br><b>{macro_ai.get('status', '---')}</b></div>
                                <div><span style="color:#64748B;">Categoria</span><br><b>{macro_ai.get('category', '---')}</b></div>
                                <div><span style="color:#64748B;">Impacto Investing</span><br><b>{analysis_event.get('bull_count', 1)} touro(s)</b></div>
                            </div>
                            <div style="margin-top:14px; color:#E5E7EB; line-height:1.55; font-size:0.94rem;">{macro_ai.get('operational_summary', '')}</div>
                            <div style="margin-top:12px;">{impacts_html}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                except StopIteration:
                    pass
                except Exception as e:
                    st.warning(f"IA Macro TTS indisponivel: {e}")

            try:
                from execution.macro_calendar_ai import interpret_event

                interpreted_history = []
                pending_history = []
                focus_history_events = [
                    event for event in investing_events
                    if str(event.get("currency", "")).upper() in {"USD", "BRL"}
                ]
                for event in reversed(focus_history_events):
                    result = interpret_event(event, macro_global_data)
                    if result.get("status") == "Interpretado":
                        interpreted_history.append((event, result))
                    else:
                        pending_history.append((event, result))
                    if len(interpreted_history) >= 5:
                        break

                if not interpreted_history:
                    interpreted_history = pending_history[:5]

                if interpreted_history:
                    history_cards = []
                    for event, result in interpreted_history:
                        score = int(result.get("risk_score", 0))
                        effect_color = "#00FFA3" if score > 20 else ("#FF4B4B" if score < -20 else "#FF9800")
                        status_color = "#00FFA3" if result.get("status") == "Interpretado" else "#FF9800"
                        actual = event.get("actual", "---") or "---"
                        forecast = event.get("forecast", "---") or "---"
                        previous = event.get("previous", "---") or "---"
                        history_cards.append(
                            f"<div style='border-bottom:1px solid #1F2937; padding:13px 0;'>"
                            f"<div style='display:flex; justify-content:space-between; gap:14px; align-items:flex-start;'>"
                            f"<div style='min-width:0;'>"
                            f"<div style='font-size:0.82rem; color:#94A3B8;'>{event.get('time', '---')} | {event.get('currency', '---')} | <b style='color:#E5E7EB;'>{event.get('event', '---')}</b> <span style='color:{status_color}; font-weight:800;'>- {result.get('status', '---')}</span></div>"
                            f"<div style='font-size:0.78rem; color:#CBD5E1; margin-top:5px;'>Atual <b>{actual}</b> | Projecao <b>{forecast}</b> | Anterior <b>{previous}</b> | Surpresa <b>{result.get('surprise_label', '---')}</b></div>"
                            f"<div style='font-size:0.9rem; color:#F8FAFC; margin-top:8px; line-height:1.5;'>{result.get('operational_summary', '')}</div>"
                            f"</div>"
                            f"<div style='text-align:right; min-width:130px;'>"
                            f"<div style='font-size:0.72rem; color:#94A3B8;'>Efeito</div>"
                            f"<div style='color:{effect_color}; font-weight:900; font-size:0.9rem;'>{result.get('risk_classification', 'Neutro')}</div>"
                            f"</div>"
                            f"</div>"
                            f"</div>"
                        )
                    st.markdown("<div id='tg-historico'></div>", unsafe_allow_html=True)
                    st.markdown(
                        f"<div style='border:1px solid #334155; border-radius:8px; padding:16px; margin:0 0 16px 0; background:#0b1220;'>"
                        f"<div style='font-size:0.78rem; color:#94A3B8; font-weight:800; text-transform:uppercase; margin-bottom:8px;'>Historico IA Macro TTS - ultimos 5 eventos USD/BRL divulgados</div>"
                        f"{''.join(history_cards)}"
                        f"</div>",
                        unsafe_allow_html=True,
                    )
            except Exception as e:
                st.warning(f"Historico IA Macro TTS indisponivel: {e}")


    with widget_col:
            investing_calendar_url = (
                "https://sslecal2.investing.com?"
                "ecoDayBackground=%230b0f17&"
                "defaultFont=%23000000&"
                "innerBorderColor=%23242b36&"
                "borderColor=%23242b36&"
                "ecoDayFontColor=%23ffffff&"
                "columns=exc_flags,exc_currency,exc_importance,exc_actual,exc_forecast,exc_previous&"
                "importance=1,2,3&"
                "features=datepicker,timezone,timeselector,filters&"
                "countries=25,6,37,72,22,17,35,43,11,12,4,5&"
                "calType=day&"
                "timeZone=12&"
                "lang=12"
            )
            st.markdown("##### Calendario Investing em tempo real")
            st.caption("Widget oficial do Investing.com com Atual, Projecao e Anterior. Ajuste o fuso no proprio widget se necessario.")
            components.iframe(investing_calendar_url, height=760, scrolling=True)

@st.fragment(run_every=300)
def secao_fluxo_estrangeiro_fragment():
    """Seção que exibe o Fluxo do Investidor Estrangeiro na B3."""
    fluxo_data = fetch_app_state("fluxo_estrangeiro_b3")
    if not fluxo_data or "records" not in fluxo_data:
        return

    st.markdown("---")
    st.markdown("#### 🌍 FLUXO ESTRANGEIRO NA B3")
    st.markdown(f"<span style='color: #666; font-size: 0.75rem; font-family: \"Roboto Mono\", monospace;'>ÚLTIMA ATUALIZAÇÃO: {fluxo_data.get('updated_at', '---')[:10]}</span>", unsafe_allow_html=True)
    
    records = fluxo_data["records"][:30] # Últimos 30 dias
    if not records:
        return
    latest_flow_date = records[0].get("date", "data não informada") if isinstance(records[0], dict) else "data não informada"
    flow_received = fluxo_data.get("updated_at")
    flow_age = format_age(age_seconds_since(flow_received))
    st.caption(f"Fonte: {fluxo_data.get('source', 'Dados de Mercado')} · observação mais recente: {latest_flow_date} · saldo em R$ mil (publicação diária; não representa fluxo intradiário). Recebido: {flow_received or 'horário não informado'} ({flow_age}).")
        
    df = pd.DataFrame(records)
    df = df.sort_values("date") # Ordem cronológica para o gráfico
    
    import plotly.graph_objects as go
    
    # Cores baseadas no valor (positivo = verde, negativo = vermelho)
    colors = ['#00FFA3' if val >= 0 else '#FF4B4B' for val in df['foreigners']]
    
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=df['date'],
        y=df['foreigners'],
        marker_color=colors,
        text=df['foreigners'].apply(lambda x: f"R$ {x/1000:,.1f}M".replace(",", "X").replace(".", ",").replace("X", ".")),
        textposition='outside',
        textfont=dict(color='#E0E0E0', size=9)
    ))
    
    fig.update_layout(
        paper_bgcolor='rgba(0,0,0,0)',
        plot_bgcolor='rgba(0,0,0,0)',
        font_family='"Roboto Mono", monospace',
        font_color='#E0E0E0',
        margin=dict(l=10, r=10, t=30, b=10),
        height=350,
        xaxis=dict(showgrid=False, title=None, tickangle=-45),
        yaxis=dict(showgrid=True, gridcolor='#1a1a1a', zeroline=True, zerolinecolor='#444', title="R$ Milhares"),
        showlegend=False
    )
    
    st.plotly_chart(fig, use_container_width=True, config={'displayModeBar': False})

@st.fragment(run_every=300)
def secao_boletim_focus_fragment():
    """Seção que exibe as expectativas do Boletim Focus no formato histórico."""
    focus_data = fetch_app_state("boletim_focus")
    if not focus_data or "years" not in focus_data:
        return
        
    st.markdown("---")
    st.markdown("#### 🇧🇷 BOLETIM FOCUS (BCB)")
    st.markdown(f"<span style='color: #666; font-size: 0.75rem; font-family: \"Roboto Mono\", monospace;'>DATA BASE: {focus_data.get('publish_date', '---')}</span>", unsafe_allow_html=True)
    focus_received = focus_data.get("updated_at")
    focus_age = format_age(age_seconds_since(focus_received))
    st.caption(f"Fonte: Banco Central do Brasil · medianas das expectativas de mercado, não taxas negociadas · recebido: {focus_received or 'horário não informado'} ({focus_age}).")
    
    years = sorted(list(focus_data["years"].keys()))
    if not years:
        return
        
    # CSS para a tabela do Focus
    st.markdown("""
    <style>
    .focus-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.75rem;
        font-family: "Roboto Mono", monospace;
    }
    .focus-table th {
        text-align: right;
        color: #888;
        padding: 4px;
        border-bottom: 1px solid #333;
        font-weight: normal;
    }
    .focus-table th:first-child {
        text-align: left;
    }
    .focus-table td {
        text-align: right;
        color: #FFF;
        padding: 4px;
        border-bottom: 1px solid #222;
    }
    .focus-table td:first-child {
        text-align: left;
        color: #AAA;
    }
    </style>
    """, unsafe_allow_html=True)
    
    cols = st.columns(len(years))
    
    for i, year in enumerate(years):
        with cols[i]:
            data_year = focus_data["years"][year]
            st.markdown(f"<div style='text-align:center; padding:5px; background-color:#1a1a1a; border-radius:5px; margin-bottom:5px;'><b style='color:#00FFA3;'>{year}</b></div>", unsafe_allow_html=True)
            
            html = "<table class='focus-table'><tr><th>Indicador</th><th>Há 4 sem</th><th>Há 1 sem</th><th>Hoje</th><th></th></tr>"
            
            indicadores = [
                ("IPCA", data_year.get("IPCA", {})),
                ("PIB", data_year.get("PIB", {})),
                ("Câmbio", data_year.get("Cambio", {})),
                ("Selic", data_year.get("Selic", {}))
            ]
            
            for nome, vals in indicadores:
                if not vals or not isinstance(vals, dict):
                    html += f"<tr><td>{nome}</td><td>---</td><td>---</td><td>---</td><td></td></tr>"
                    continue
                    
                v4 = vals.get("4_sem")
                v1 = vals.get("1_sem")
                v0 = vals.get("hoje")
                
                # Formatters
                def f_val(x):
                    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if x is not None else "---"
                
                v4_str = f_val(v4)
                v1_str = f_val(v1)
                v0_str = f_val(v0)
                
                # Setas de tendência
                seta = ""
                if v0 is not None and v1 is not None:
                    if v0 > v1: seta = "<span style='color:#FF4B4B'>▲</span>" # Subiu (Vermelho se IPCA/Selic, mas mantendo simples)
                    elif v0 < v1: seta = "<span style='color:#00FFA3'>▼</span>" # Caiu
                    else: seta = "<span style='color:#888'>=</span>"
                
                html += f"<tr><td>{nome}</td><td>{v4_str}</td><td>{v1_str}</td><td><b>{v0_str}</b></td><td>{seta}</td></tr>"
                
            html += "</table>"
            st.markdown(html, unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PÁGINAS DO DASHBOARD
# ══════════════════════════════════════════════════════════════════════════════

REGIME_JUROS_EXCEL_PATH = r"C:\Users\Mini PC\Documents\ANALISE JUROS\Curva_DI_RTD_Monitor_PrecoTempo.xlsx"
REGIME_JUROS_SNAPSHOT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "regime_juros_snapshot.json")


@st.cache_data(ttl=5, show_spinner=False)
def get_regime_juros_indice_atual():
    """Le apenas os campos principais da aba Indice Atual do monitor RTD de DI."""
    try:
        from openpyxl import load_workbook

        online_snapshot = fetch_app_state_fast("regime_juros")
        if isinstance(online_snapshot, dict):
            online_snapshot["source"] = online_snapshot.get("source") or "supabase"
            return online_snapshot

        if os.path.exists(REGIME_JUROS_EXCEL_PATH):
            wb = load_workbook(REGIME_JUROS_EXCEL_PATH, data_only=True, read_only=True)
            ws = wb["Indice Atual"]
            return {
                "taxa_sintetica": ws["E2"].value,
                "variacao_bps": ws["H2"].value,
                "regime_estrutural": ws["K2"].value,
                "updated_at": datetime.fromtimestamp(
                    os.path.getmtime(REGIME_JUROS_EXCEL_PATH),
                    ZoneInfo("America/Sao_Paulo"),
                ).strftime("%H:%M:%S"),
                "source": "excel_rtd_saved",
            }

        if os.path.exists(REGIME_JUROS_SNAPSHOT_PATH):
            with open(REGIME_JUROS_SNAPSHOT_PATH, "r", encoding="utf-8") as fp:
                snapshot = json.load(fp)
            snapshot["source"] = snapshot.get("source") or "snapshot"
            return snapshot

        return {"error": "Arquivo Excel de juros e snapshot nao encontrados."}
    except Exception as exc:
        return {"error": str(exc)}


def render_regime_juros_section():
    data = get_regime_juros_indice_atual()
    if data.get("error"):
        st.info(f"REGIME DE JUROS indisponivel: {data['error']}")
        return

    try:
        taxa = float(data.get("taxa_sintetica") or 0)
    except (TypeError, ValueError):
        taxa = 0.0
    try:
        variacao = float(data.get("variacao_bps") or 0)
    except (TypeError, ValueError):
        variacao = 0.0

    regime = html.escape(str(data.get("regime_estrutural") or "---"))
    var_color = "#00FFA3" if variacao >= 0 else "#FF4B4B"
    regime_color = "#FF9800" if "bear" in regime.lower() else ("#00FFA3" if "bull" in regime.lower() else "#94A3B8")
    taxa_fmt = f"{taxa:.3f}".replace(".", ",")
    var_fmt = f"{variacao:+.2f}".replace(".", ",")
    updated_raw = str(data.get("updated_at") or "---")
    updated = html.escape(updated_raw)
    freshness_label = "sem horario"
    freshness_color = "#64748B"
    try:
        if len(updated_raw) >= 19:
            updated_dt = datetime.strptime(updated_raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        elif len(updated_raw) >= 8:
            today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
            parsed_time = datetime.strptime(updated_raw[:8], "%H:%M:%S").time()
            updated_dt = datetime.combine(today, parsed_time, tzinfo=ZoneInfo("America/Sao_Paulo"))
        else:
            updated_dt = None
        if updated_dt:
            age_seconds = max(0, int((datetime.now(ZoneInfo("America/Sao_Paulo")) - updated_dt).total_seconds()))
            age_minutes = age_seconds // 60
            if age_seconds <= 90:
                freshness_label = "ao vivo"
                freshness_color = "#00FFA3"
            elif age_minutes <= 10:
                freshness_label = f"{age_minutes} min atras"
                freshness_color = "#FFB020"
            else:
                freshness_label = f"atrasado {age_minutes} min"
                freshness_color = "#FF4B4B"
    except Exception:
        pass
    source_map = {
        "excel_rtd_live": "Supabase | Excel RTD ao vivo",
        "excel_rtd_saved": "Excel salvo",
        "supabase": "Supabase RTD",
        "snapshot_excel_local": "Snapshot local",
        "snapshot": "Snapshot local",
    }
    source = source_map.get(str(data.get("source") or ""), "Snapshot local")

    st.markdown(
        f"""
        <section style="margin:10px 0 14px; padding:12px 14px; border:1px solid #243244; border-radius:8px; background:#0B1220;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
            <div>
              <div style="font-size:0.72rem; color:#93C5FD; font-weight:900; letter-spacing:.08em; text-transform:uppercase;">Regime de Juros</div>
              <div style="font-size:0.68rem; color:#64748B; margin-top:2px;">Indice Atual | {source} | Atualizado {updated} <span style="color:{freshness_color}; font-weight:900;">{html.escape(freshness_label)}</span></div>
            </div>
            <div style="display:flex; gap:10px; flex-wrap:wrap;">
              <div style="min-width:150px; padding:9px 12px; border:1px solid #1E293B; border-radius:8px; background:#0F172A;">
                <div style="font-size:0.66rem; color:#94A3B8; font-weight:800;">Taxa Sintetica</div>
                <div style="font-size:1.35rem; color:#FFFFFF; font-weight:950; line-height:1.1;">{taxa_fmt}</div>
              </div>
              <div style="min-width:150px; padding:9px 12px; border:1px solid #1E293B; border-radius:8px; background:#0F172A;">
                <div style="font-size:0.66rem; color:#94A3B8; font-weight:800;">Variacao bps</div>
                <div style="font-size:1.35rem; color:{var_color}; font-weight:950; line-height:1.1;">{var_fmt}</div>
              </div>
              <div style="min-width:210px; padding:9px 12px; border:1px solid {regime_color}88; border-radius:8px; background:{regime_color}18;">
                <div style="font-size:0.66rem; color:#CBD5E1; font-weight:800;">Regime Estrutural</div>
                <div style="font-size:1.05rem; color:#FFFFFF; font-weight:950; line-height:1.15;">{regime}</div>
              </div>
            </div>
          </div>
        </section>
        """,
        unsafe_allow_html=True,
    )


@st.fragment(run_every=1800)
def render_b3_settlements_section():
    """Ajustes oficiais EOD dos contratos frontais WIN e WDO."""
    payload = fetch_app_state_cached("b3_settlements")

    if st.button("Atualizar ajustes B3", key="refresh_b3_settlements", use_container_width=True):
        with st.spinner("Buscando o ultimo boletim oficial BVBG.187..."):
            try:
                from execution.fetch_b3_settlements import get_b3_settlements

                payload = get_b3_settlements(force_download=True)
                if supabase:
                    ok, warning = sync_app_state_value("b3_settlements", payload)
                    if warning:
                        st.warning(warning)
                    elif ok:
                        st.success("Ajustes oficiais atualizados.")
                fetch_app_state_cached.clear()
                fetch_app_state_fast.clear()
                st.session_state["b3_settlements_local"] = payload
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao atualizar ajustes B3: {exc}")

    payload = st.session_state.get("b3_settlements_local") or payload
    contracts = payload.get("contracts", {}) if isinstance(payload, dict) else {}
    if not contracts:
        st.info("Ajustes oficiais de WIN/WDO ainda nao foram carregados. Use Atualizar ajustes B3.")
        return

    def card(symbol):
        item = contracts.get(symbol, {})
        settlement = item.get("settlement")
        previous = item.get("previous_settlement")
        points = item.get("change_points")
        percent = item.get("change_percent")
        color = "#00FFA3" if (points or 0) >= 0 else "#FF4B4B"

        def number(value, decimals=2):
            if value is None:
                return "---"
            return f"{float(value):,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")

        settlement_decimals = 0 if symbol == "WIN" else 3
        levels = item.get("deviation_levels") or {}
        if not levels and settlement is not None:
            try:
                from execution.fetch_b3_settlements import build_settlement_levels

                levels = build_settlement_levels(
                    float(settlement),
                    0.5 if symbol == "WIN" else 0.25,
                    tick_size=5 if symbol == "WIN" else 0.5,
                )
            except Exception:
                levels = {}

        def level_rows(entries, level_color, reverse=False):
            ordered = list(reversed(entries)) if reverse else entries
            rows = []
            for entry in ordered:
                pct = float(entry.get("percent") or 0)
                rows.append(
                    f'<div style="display:grid; grid-template-columns:58px 1fr; gap:10px; padding:5px 7px; border-bottom:1px solid #1E293B;">'
                    f'<span style="color:{level_color}; font-size:.69rem; font-weight:900; align-self:center;">{pct:+.2f}%</span>'
                    f'<span style="text-align:right; line-height:1.2;">'
                    f'<strong style="color:#F8FAFC; font-size:.76rem;">{number(entry.get("price"), settlement_decimals)}</strong><br>'
                    f'<small style="color:#64748B; font-size:.60rem;">Zona {number(entry.get("zone_lower"), settlement_decimals)} - {number(entry.get("zone_upper"), settlement_decimals)}</small>'
                    f'</span></div>'
                )
            return "".join(rows)

        upper_rows = level_rows(levels.get("up", []), "#00FFA3", reverse=True)
        lower_rows = level_rows(levels.get("down", []), "#FF6B6B")
        return f"""
          <div style="flex:1; min-width:260px; border:1px solid #26364A; border-radius:7px; padding:13px 15px; background:#0F172A;">
            <div style="display:grid; grid-template-columns:1fr; background:#0B1220; border:1px solid #1E293B; border-radius:5px; overflow:hidden; margin-bottom:9px;">
              {upper_rows}
            </div>
            <div style="display:flex; justify-content:space-between; gap:12px; align-items:center;">
              <div>
                <div style="font-size:.68rem; color:#94A3B8; font-weight:900;">{symbol} | {html.escape(str(item.get('ticker') or '---'))}</div>
                <div style="font-size:1.45rem; color:#F8FAFC; font-weight:950; margin-top:3px;">{number(settlement, settlement_decimals)}</div>
              </div>
              <div style="text-align:right; color:{color}; font-weight:950; font-size:1rem;">{number(points, settlement_decimals)}<br><span style="font-size:.72rem;">{number(percent, 2)}%</span></div>
            </div>
            <div style="display:grid; grid-template-columns:1fr; background:#0B1220; border:1px solid #1E293B; border-radius:5px; overflow:hidden; margin-top:9px;">
              {lower_rows}
            </div>
            <div style="font-size:.68rem; color:#64748B; margin-top:8px;">Ajuste anterior {number(previous, settlement_decimals)} | {int(item.get('regular_transactions') or 0):,} negocios</div>
          </div>
        """

    reference_date = html.escape(str(payload.get("date") or "---"))
    st.markdown(
        f"""
        <section style="margin:10px 0 14px; padding:13px 14px; border:1px solid #243244; border-radius:8px; background:#0B1220;">
          <div style="display:flex; justify-content:space-between; gap:10px; flex-wrap:wrap; margin-bottom:10px;">
            <div>
              <div style="font-size:.74rem; color:#FFB020; font-weight:950; letter-spacing:.07em; text-transform:uppercase;">Ajustes oficiais B3</div>
              <div style="font-size:.68rem; color:#64748B; margin-top:2px;">Pregao {reference_date} | BVBG.187.01 | Referencia EOD, nao e cotacao ao vivo</div>
            </div>
          </div>
          <div style="display:flex; gap:10px; flex-wrap:wrap;">{card('WIN')}{card('WDO')}</div>
        </section>
        """,
        unsafe_allow_html=True,
    )


def render_terminal_lightweight_copy():
    """Renderiza uma copia do grafico proprietario no Terminal de Trading."""
    try:
        from lightweight_chart_component import render_lightweight_chart_html
    except Exception as exc:
        st.info(f"Grafico proprietario indisponivel: {exc}")
        return

    st.markdown("#### Motor de reversao - copia")
    st.caption("Grafico proprietario Lightweight Charts com motor de reversao, bandas, VWAP, ATR e configuracoes operacionais.")
    components.html(
        render_lightweight_chart_html(
            signal_mode="reversal",
            chart_title="Motor de reversao - copia",
            instance_id="terminal_reversal_copy",
        ),
        height=1120,
        scrolling=True,
    )


def pagina_terminal():
    """Renderiza o terminal principal de trading."""
    painel_tickers_topo()
    global_data = get_global_markets_data()
    render_regime_juros_section()
    render_di_brasil_regime_panel(global_data=global_data, compact=True)
    render_terminal_market_brief(global_data=global_data)

    st.markdown("#### CONTEXTO OPERACIONAL")
    if st.session_state.get("terminal_rtd_loaded", False):
        if st.button("Ocultar painel RTD", key="terminal_rtd_hide"):
            st.session_state["terminal_rtd_loaded"] = False
            st.rerun()
        painel_topo_rtd()
        painel_inferior_rtd()
    elif st.button("Carregar painel RTD", key="terminal_rtd_load", type="primary"):
        st.session_state["terminal_rtd_loaded"] = True
        st.rerun()

    render_b3_settlements_section()
    secao_boletim_focus_fragment() # Estático/Lento (300s)
    secao_fluxo_estrangeiro_fragment() # Fluxo B3 (300s)

    st.markdown("#### ANÁLISE E GRÁFICOS")
    show_macro_embed = st.toggle(
        "Mostrar painel Koyfin",
        value=False,
        key="terminal_koyfin_enabled",
        help="O painel Koyfin é externo e opcional; os cálculos do dashboard não dependem dele.",
    )
    if show_macro_embed:
        render_koyfin_terminal_trading_embed()

    show_market_modules = st.toggle(
        "Carregar Top Movers e gráficos intradiários",
        value=False,
        key="terminal_market_modules_enabled",
        help="Consulta fontes externas e pode levar alguns segundos. Os resultados usam cache.",
    )
    if show_market_modules:
        render_top_movers_brasil()
        render_terminal_global_line_chart()
        render_terminal_interest_rate_tv_comparison()
        render_ewz_vwap_vol_plotly_chart()

    show_technical_chart = st.toggle(
        "Carregar gráfico técnico proprietário",
        value=False,
        key="terminal_lightweight_enabled",
        help="Abre a cópia do gráfico Lightweight com motor de reversão e indicadores técnicos.",
    )
    if show_technical_chart:
        render_terminal_lightweight_copy()

    secao_ia_fragment()

def pagina_market_report():
    """Página dedicada ao Market Report Institucional."""
    painel_tickers_topo()
    secao_market_report_fragment()


@st.cache_data(ttl=1200, show_spinner=False)
def _fetch_terminal_b3_report_cached():
    from execution.terminal_b3 import download_terminal_b3_history

    return download_terminal_b3_history()


@st.cache_data(ttl=300, show_spinner=False)
def _fetch_resumo_b3_quotes():
    """Small daily Yahoo basket for the landing page; never presented as live."""
    import yfinance as yf

    symbols = ["BOVA11.SA", "PETR4.SA", "VALE3.SA", "ITUB4.SA", "BBAS3.SA", "WEGE3.SA", "ABEV3.SA"]
    data = yf.download(
        symbols, period="3mo", interval="1d", group_by="ticker", auto_adjust=True,
        progress=False, threads=False, timeout=10,
    )
    rows = []
    if data is None or data.empty:
        return rows
    for ticker in symbols:
        try:
            frame = data[ticker] if isinstance(data.columns, pd.MultiIndex) else data
            close = pd.to_numeric(frame["Close"], errors="coerce").dropna()
            if len(close) < 2:
                continue
            rows.append({
                "symbol": ticker.removesuffix(".SA"),
                "price": float(close.iloc[-1]),
                "change_1d": (float(close.iloc[-1]) / float(close.iloc[-2]) - 1) * 100,
                "change_5d": (float(close.iloc[-1]) / float(close.iloc[-6]) - 1) * 100 if len(close) >= 6 else None,
                "date": pd.Timestamp(close.index[-1]).date().isoformat(),
            })
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    return rows


@st.fragment(run_every=2)
def render_resumo_quote_boards(br_rows):
    global_data = get_global_markets_data() or {}
    categories = global_data.get("categories", global_data) if isinstance(global_data, dict) else {}
    by_symbol = {}
    for rows in categories.values():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in (row.get("symbol"), row.get("ticker"), row.get("name"), row.get("display_symbol"), row.get("underlying")):
                if key:
                    by_symbol[str(key).upper()] = row

    world_specs = [
        ("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq 100"),
        ("AAPL", "Apple"), ("MSFT", "Microsoft"), ("GOOGL", "Alphabet"),
        ("AMZN", "Amazon"), ("META", "Meta"), ("NVDA", "NVIDIA"), ("TSLA", "Tesla"),
    ]
    commodity_specs = [
        (("GC=F", "GOLD", "OURO"), "Ouro"),
        (("BZ=F", "BRENT OIL", "BRENT"), "Petróleo Brent"),
        (("CL=F", "WTI OIL", "WTI"), "Petróleo WTI"),
    ]
    quote_history = dict(st.session_state.get("resumo_quote_history", {}))
    pulse_until = dict(st.session_state.get("resumo_quote_pulse_until", {}))
    pulse_direction = dict(st.session_state.get("resumo_quote_pulse_direction", {}))
    now_mono = time.monotonic()

    def quote_card(symbol, name, price, change, source, live=False, weekly=None, currency="$"):
        if price is None:
            return ""
        try:
            price_value = float(price)
            change_value = float(change) if change is not None else None
        except (TypeError, ValueError, OverflowError):
            return ""
        prior = quote_history.get(symbol)
        if live and prior is not None and abs(price_value - float(prior)) > max(abs(float(prior)) * 1e-9, 1e-10):
            pulse_direction[symbol] = "up" if price_value > float(prior) else "down"
            pulse_until[symbol] = now_mono + 1.8
        quote_history[symbol] = price_value
        pulse = f" pulse-{pulse_direction.get(symbol, '')}" if live and now_mono < pulse_until.get(symbol, 0) else ""
        move_class = "positive" if change_value is not None and change_value >= 0 else "negative"
        precision = 6 if currency.strip() == "US$" and price_value < 1 else 4 if currency.strip() == "US$" and price_value < 100 else 2
        price_label = f"{currency.strip()} {price_value:,.{precision}f}"
        change_label = f"{change_value:+.2f}%" if change_value is not None else "sem variação"
        sublabel = "5 pregões " + (f"{float(weekly):+.2f}%" if weekly is not None else "—") if weekly is not None or not live else source
        source_label = "WS AO VIVO" if live else source
        return (
            f"<article class='resumo-quote{pulse}' title='{html.escape(str(source), quote=True)}'>"
            f"<div class='resumo-quote-head'><span class='resumo-quote-symbol'>{html.escape(str(symbol))}</span>"
            f"<span class='resumo-quote-source'>{html.escape(source_label)}</span></div>"
            f"<div class='resumo-quote-name'>{html.escape(str(name))}</div>"
            f"<div class='resumo-quote-price'>{price_label}</div>"
            f"<div class='resumo-quote-foot'><span class='resumo-quote-change {move_class}'>{change_label}</span>"
            f"<span class='resumo-quote-extra'>{html.escape(str(sublabel))}</span></div></article>"
        )

    st.markdown("#### Grades de cotações")
    st.markdown("""
    <style>
      .resumo-boards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;align-items:start}
      .resumo-board{min-width:0;border:1px solid #273241;border-radius:7px;background:#0d1219;padding:12px}
      .resumo-board-title{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:0 0 10px;color:#f1f5f9;font-size:.94rem;font-weight:800}
      .resumo-board-meta{color:#91a0b2;font-size:.65rem;font-weight:600}
      .resumo-quote-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px}
      .resumo-quote{min-width:0;min-height:88px;padding:9px;border:1px solid #26313e;border-radius:5px;background:#111923;overflow:hidden}
      .resumo-quote-head{display:flex;justify-content:space-between;align-items:center;gap:5px}
      .resumo-quote-symbol{color:#f4f7fb;font-size:.76rem;font-weight:850;white-space:nowrap}
      .resumo-quote-source{color:#38bdf8;font-size:.54rem;font-weight:800;white-space:nowrap}
      .resumo-quote-name{margin-top:2px;color:#8795a6;font-size:.62rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .resumo-quote-price{margin-top:7px;color:#f3f6fa;font-size:.94rem;font-weight:800;font-variant-numeric:tabular-nums;white-space:nowrap}
      .resumo-quote-foot{display:flex;justify-content:space-between;align-items:center;gap:4px;margin-top:5px}
      .resumo-quote-change{font-size:.68rem;font-weight:850;font-variant-numeric:tabular-nums;white-space:nowrap}
      .resumo-quote-change.positive{color:#18c78b}.resumo-quote-change.negative{color:#f05d68}
      .resumo-quote-extra{min-width:0;color:#8190a2;font-size:.56rem;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      @keyframes resumo-pulse-up{0%,100%{background:#111923;border-color:#26313e}25%,65%{background:#10382b;border-color:#20c98b;box-shadow:0 0 14px #18c78b35}45%{background:#17251f}}
      @keyframes resumo-pulse-down{0%,100%{background:#111923;border-color:#26313e}25%,65%{background:#3a2026;border-color:#f05d68;box-shadow:0 0 14px #f05d6838}45%{background:#281d22}}
      .resumo-quote.pulse-up{animation:resumo-pulse-up 1.5s ease-out both}.resumo-quote.pulse-down{animation:resumo-pulse-down 1.5s ease-out both}
      @media(max-width:1350px){.resumo-boards{grid-template-columns:repeat(2,minmax(0,1fr))}}
      @media(max-width:700px){.resumo-boards{grid-template-columns:1fr}.resumo-quote-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
      @media(prefers-reduced-motion:reduce){.resumo-quote.pulse-up,.resumo-quote.pulse-down{animation:none}}
    </style>
    """, unsafe_allow_html=True)
    world_cards = []
    for symbol, name in world_specs:
        quote = by_symbol.get(symbol, {})
        price = quote.get("price") or quote.get("regular_price") or quote.get("last_price")
        change = quote.get("change") or quote.get("change_24h") or quote.get("regular_change")
        source = quote.get("source") or "Fonte alternativa"
        live = bool(quote.get("is_realtime")) and "WebSocket" in str(source)
        age = quote.get("age_seconds")
        if live and age is not None:
            source = f"{source} · {int(age)}s · {quote.get('market_type') or 'perpétuo'}"
        world_cards.append(quote_card(symbol.replace("^", ""), name, price, change, source, live=live, currency="$"))

    quote_assets = [row for rows in categories.values() if isinstance(rows, list) for row in rows if isinstance(row, dict)]
    commodity_cards = []
    for aliases, name in commodity_specs:
        quote = _resumo_match_quote(quote_assets, aliases)
        price = quote.get("price") or quote.get("regular_price") or quote.get("last_price")
        change = quote.get("change") if quote.get("change") is not None else quote.get("change_24h")
        source = quote.get("source") or "Fonte alternativa"
        live = bool(quote.get("is_realtime")) and "WebSocket" in str(source)
        age = quote.get("age_seconds")
        if live and age is not None:
            source = f"{source} · {int(age)}s · {quote.get('market_type') or 'perpétuo'}"
        commodity_cards.append(quote_card(aliases[0], name, price, change, source, live=live, currency="$"))

    brazil_cards = []
    for row in br_rows or []:
        brazil_cards.append(quote_card(
            row["symbol"], row["symbol"], row.get("price"), row.get("change_1d"),
            f"Yahoo diário · {row.get('date') or 'sessão recente'}", live=False,
            weekly=row.get("change_5d"), currency="R$",
        ))
    from execution.summary_brazil_quotes import (
        resolve_summary_brazil_quotes,
        summary_brazil_subscriptions,
    )

    brazil_hub = get_cryptodash_realtime_hub()
    brazil_hub.configure_group("resumo_brazil_adr", summary_brazil_subscriptions())
    pbr_quote = resolve_summary_brazil_quotes(brazil_hub.latest_quotes()).get("PBR") or {}
    if pbr_quote:
        age = pbr_quote.get("age_seconds")
        age_label = f"BingX WebSocket · {int(age)}s · perpétuo ADR" if age is not None else "BingX WebSocket · perpétuo ADR"
        brazil_cards.append(quote_card(
            "PBR", "Petrobras · ADR em USD", pbr_quote.get("price"), pbr_quote.get("change_24h"),
            age_label, live=True, currency="US$",
        ))
    brazil_session = max((row.get("date", "") for row in br_rows or []), default="sem dado")
    world_source_note = "WS Binance / OKX / BingX · ações tokenizadas e índices perpétuos sintéticos"
    brazil_source_note = f"Ações B3: Yahoo · fechamento diário ({brazil_session}) · PBR: BingX WebSocket · ADR/perpétuo em USD, não PETR4"

    from execution.summary_crypto_quotes import (
        SUMMARY_CRYPTO_ASSETS,
        SUMMARY_CRYPTO_LABELS,
        resolve_summary_crypto_quotes,
        summary_crypto_subscriptions,
    )

    crypto_hub = get_cryptodash_realtime_hub()
    crypto_hub.configure_group("resumo_crypto", summary_crypto_subscriptions())
    crypto_quotes = resolve_summary_crypto_quotes(crypto_hub.latest_quotes())
    if len(crypto_quotes) < len(SUMMARY_CRYPTO_ASSETS):
        try:
            fallback = _fetch_resumo_crypto_rest_cached() or {}
            crypto_quotes = resolve_summary_crypto_quotes(
                crypto_hub.latest_quotes(), fallback.get("quotes") or []
            )
        except Exception:
            pass
    crypto_cards = []
    for asset in SUMMARY_CRYPTO_ASSETS:
        quote = crypto_quotes.get(asset) or {}
        try:
            price = float(quote.get("price"))
            change = float(quote.get("change_pct_24h")) if quote.get("change_pct_24h") is not None else None
            if not math.isfinite(price) or price <= 0:
                price = None
        except (TypeError, ValueError, OverflowError):
            price, change = None, None
        source = str(quote.get("source") or "Aguardando cotação")
        age = quote.get("age_seconds")
        live = bool(quote.get("is_realtime"))
        if live and age is not None:
            try:
                source = f"{source} · {int(float(age))}s"
            except (TypeError, ValueError, OverflowError):
                pass
        crypto_cards.append(quote_card(
            asset, SUMMARY_CRYPTO_LABELS[asset], price, change, source,
            live=live, currency="US$",
        ))

    st.markdown(
        "<div class='resumo-boards'>"
        f"<section class='resumo-board'><h3 class='resumo-board-title'>Mundo <span class='resumo-board-meta'>WS quando disponível</span></h3>"
        f"<div class='resumo-quote-grid'>{''.join(world_cards) or '<div class=\"resumo-quote-name\">Cotações ainda indisponíveis</div>'}</div>"
        f"<div class='resumo-board-meta' style='margin-top:9px'>{html.escape(world_source_note)}</div></section>"
        f"<section class='resumo-board'><h3 class='resumo-board-title'>Brasil <span class='resumo-board-meta'>B3 + ADR ao vivo</span></h3>"
        f"<div class='resumo-quote-grid'>{''.join(brazil_cards) or '<div class=\"resumo-quote-name\">Cotações B3 indisponíveis</div>'}</div>"
        f"<div class='resumo-board-meta' style='margin-top:9px'>{html.escape(brazil_source_note)}</div></section>"
        f"<section class='resumo-board'><h3 class='resumo-board-title'>Commodities <span class='resumo-board-meta'>ouro · Brent · WTI</span></h3>"
        f"<div class='resumo-quote-grid'>{''.join(commodity_cards) or '<div class=\"resumo-quote-name\">Cotações indisponíveis</div>'}</div>"
        "<div class='resumo-board-meta' style='margin-top:9px'>WebSocket quando disponível · proxies sintéticos identificados na origem</div></section>"
        f"<section class='resumo-board'><h3 class='resumo-board-title'>Cripto <span class='resumo-board-meta'>variação móvel 24h</span></h3>"
        f"<div class='resumo-quote-grid'>{''.join(crypto_cards) or '<div class=\"resumo-quote-name\">Cotações cripto indisponíveis</div>'}</div>"
        "<div class='resumo-board-meta' style='margin-top:9px'>WebSocket priorizado · REST como fallback</div></section>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.session_state["resumo_quote_history"] = quote_history
    st.session_state["resumo_quote_pulse_until"] = pulse_until
    st.session_state["resumo_quote_pulse_direction"] = pulse_direction


RESUMO_FOCUS_ASSETS = (
    {"key": "US02Y", "label": "Treasury 2Y", "kind": "yield", "aliases": ("US02Y", "FRED:DGS2", "US 02Y (YIELD)", "US TREASURY 2Y")},
    {"key": "US10Y", "label": "Treasury 10Y", "kind": "yield", "aliases": ("US10Y", "^TNX", "US 10Y (YIELD)", "US TREASURY 10Y")},
    {"key": "US30Y", "label": "Treasury 30Y", "kind": "yield", "aliases": ("US30Y", "^TYX", "US 30Y (YIELD)", "US TREASURY 30Y")},
    {"key": "DXY", "label": "DXY", "kind": "price", "aliases": ("DX-Y.NYB", "DXY", "DXY (DÓLAR INDEX)")},
    {"key": "SPX", "label": "S&P 500", "kind": "price", "aliases": ("^GSPC", "S&P 500", "SPX")},
    {"key": "EURUSD", "label": "EUR/USD", "kind": "price", "aliases": ("EURUSD=X", "EURUSD", "EUR/USD")},
    {"key": "AUDJPY", "label": "AUD/JPY", "kind": "price", "aliases": ("AUDJPY=X", "AUDJPY", "AUD/JPY")},
    {"key": "EWZ", "label": "EWZ", "kind": "price", "aliases": ("EWZ", "EWZ (BRAZIL ETF)")},
    {"key": "USDTBRL", "label": "USDT/BRL", "kind": "price", "aliases": ("USDBRL", "USDTBRL", "USDT/BRL", "BRL=X", "USD/BRL", "USDBRL (COMERCIAL)")},
    {"key": "BRLUSD", "label": "BRL/USD", "kind": "price", "aliases": ("BRLUSD", "BRL/USD")},
    {"key": "GOLD", "label": "Ouro", "kind": "price", "aliases": ("GC=F", "GOLD", "OURO")},
    {"key": "BRENT", "label": "Petróleo Brent", "kind": "price", "aliases": ("BZ=F", "BRENT OIL", "BRENT")},
    {"key": "WTI", "label": "Petróleo WTI", "kind": "price", "aliases": ("CL=F", "WTI OIL", "WTI")},
)
from execution.summary_crypto_quotes import SUMMARY_CRYPTO_ASSETS, SUMMARY_CRYPTO_LABELS
from execution.summary_fx_quotes import (
    SUMMARY_FX_ASSETS,
    SUMMARY_FX_LABELS,
    resolve_summary_fx_quotes,
    summary_fx_subscriptions,
)
from execution.summary_movement_labels import classify_group_movement
from execution.summary_tech_quotes import (
    SUMMARY_TECH_ASSETS,
    SUMMARY_TECH_LABELS,
    resolve_summary_tech_quotes,
    summary_tech_subscriptions,
)

RESUMO_CRYPTO_KEYS = tuple(SUMMARY_CRYPTO_ASSETS)
RESUMO_FX_KEYS = tuple(SUMMARY_FX_ASSETS)
RESUMO_TECH_KEYS = tuple(SUMMARY_TECH_ASSETS)
RESUMO_FOCUS_ASSETS += (
    {"key": "VIX", "label": "VIX", "kind": "price", "aliases": ("^VIX", "VIX")},
    {"key": "PBR", "label": "Petrobras · ADR", "kind": "price", "aliases": ("PBR",)},
)
RESUMO_FOCUS_ASSETS += tuple(
    {"key": asset, "label": SUMMARY_CRYPTO_LABELS[asset], "kind": "crypto", "aliases": (asset,)}
    for asset in RESUMO_CRYPTO_KEYS
)
RESUMO_FOCUS_ASSETS += tuple(
    {"key": asset, "label": SUMMARY_TECH_LABELS[asset], "kind": "price", "aliases": (asset,)}
    for asset in RESUMO_TECH_KEYS
)
RESUMO_FOCUS_ASSETS += tuple(
    {"key": asset, "label": SUMMARY_FX_LABELS[asset], "kind": "price", "aliases": (asset,)}
    for asset in RESUMO_FX_KEYS
)


def _resumo_match_quote(assets, aliases):
    wanted = {unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().casefold().replace(" ", "") for value in aliases}
    for item in assets:
        values = [item.get(field) for field in ("symbol", "ticker", "name", "display_symbol", "underlying", "source_symbol")]
        normalized = {
            unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().casefold().replace(" ", "")
            for value in values if value
        }
        if wanted & normalized:
            return item
    return {}


def _resumo_inverse_fx_quote(quote, *, symbol, name):
    """Create an inverse FX quote while preserving source and freshness metadata."""
    if not isinstance(quote, dict):
        return {}
    try:
        price = float(quote.get("price") or quote.get("regular_price") or quote.get("last_price"))
        if not math.isfinite(price) or price <= 0:
            return {}
    except (TypeError, ValueError, OverflowError):
        return {}
    inverse = dict(quote, symbol=symbol, name=name, price=1 / price)
    inverse["source"] = f"Inverse · {quote.get('source') or 'FX source'}"
    inverse["derived_from"] = quote.get("symbol") or quote.get("source_symbol") or "USDT/BRL"
    for field in ("prev_close", "previous_close", "regular_prev_close"):
        try:
            value = float(quote.get(field))
            if math.isfinite(value) and value > 0:
                inverse[field] = 1 / value
        except (TypeError, ValueError, OverflowError):
            continue
    for field in ("change", "change_24h", "regular_change"):
        try:
            pct = float(quote.get(field))
            if math.isfinite(pct) and 1 + pct / 100 > 0:
                inverse[field] = (1 / (1 + pct / 100) - 1) * 100
        except (TypeError, ValueError, OverflowError):
            continue
    if quote.get("change_basis") == "exchange_rolling_24h":
        try:
            original_change = float(quote.get("change_24h") if quote.get("change_24h") is not None else quote.get("change"))
            inverse_change = (1 / (1 + original_change / 100) - 1) * 100
            if 1 + inverse_change / 100 > 0:
                inverse["prev_close"] = inverse["price"] / (1 + inverse_change / 100)
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            pass
    return inverse


@st.cache_data(ttl=30, show_spinner=False)
def _fetch_resumo_audjpy_rest(instrument: str):
    """Small, cached BingX-only fallback; avoid loading the full CryptoDash universe."""
    from execution.crypto_common import request_json, safe_float

    payload, _ = request_json(
        "https://open-api.bingx.com/openApi/swap/v2/quote/ticker",
        params={"symbol": instrument},
        timeout=5,
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        candidates = [data]
    elif isinstance(data, list):
        candidates = data
    else:
        candidates = []
    item = next((row for row in candidates if str(row.get("symbol") or instrument).upper() == instrument.upper()), None)
    if not item:
        return {}
    price = safe_float(item.get("lastPrice") or item.get("last_price"))
    if not price or price <= 0:
        return {}
    stamp_ms = safe_float(item.get("closeTime") or item.get("time") or item.get("timestamp"))
    age = max(0, int(time.time() - stamp_ms / 1000)) if stamp_ms else None
    return {
        "price": price,
        "change_pct_24h": safe_float(item.get("priceChangePercent") or item.get("changePercent")),
        "source": "BingX REST fallback",
        "source_symbol": instrument,
        "age_seconds": age,
        "market_type": "Índice Forex perpétuo",
    }


def _resumo_focus_snapshot():
    """Resolve the summary's cross-asset basket and share the existing AUD/JPY WS."""
    from execution.cryptodash import BINGX_FX_INSTRUMENTS
    from execution.summary_crypto_quotes import resolve_summary_crypto_quotes, summary_crypto_subscriptions
    from execution.summary_brazil_quotes import (
        resolve_summary_brazil_quotes,
        summary_brazil_subscriptions,
    )

    hub = get_cryptodash_realtime_hub()
    audjpy_instrument = BINGX_FX_INSTRUMENTS["AUDJPY"]
    hub.configure_group("resumo_focus", {
        "BingX": [{"asset": "AUDJPY", "instrument": audjpy_instrument, "market_type": "Perpétuo"}],
    })
    hub.configure_group("resumo_crypto", summary_crypto_subscriptions())
    hub.configure_group("resumo_fx", summary_fx_subscriptions())
    hub.configure_group("resumo_tech_stocks", summary_tech_subscriptions())
    hub.configure_group("resumo_brazil_adr", summary_brazil_subscriptions())
    global_data = get_global_markets_data() or {}
    categories = global_data.get("categories", global_data) if isinstance(global_data, dict) else {}
    assets = [item for rows in categories.values() if isinstance(rows, list) for item in rows if isinstance(item, dict)]
    latest = hub.latest_quotes()
    now = time.time()
    audjpy_tick = latest.get(("BingX", "AUDJPY", "Perpétuo")) or {}
    try:
        audjpy_age = max(0, int(now - float(audjpy_tick.get("received_at"))))
        if audjpy_age > 20:
            audjpy_tick = {}
    except (TypeError, ValueError, OverflowError):
        audjpy_tick = {}
    audjpy_rest = {}
    if not audjpy_tick:
        try:
            audjpy_rest = _fetch_resumo_audjpy_rest(audjpy_instrument) or {}
        except Exception:
            audjpy_rest = {}

    resolved = {}
    for spec in RESUMO_FOCUS_ASSETS:
        quote = _resumo_match_quote(assets, spec["aliases"])
        if spec["key"] == "AUDJPY" and audjpy_tick:
            quote = dict(quote)
            quote.update({
                "price": audjpy_tick.get("price"),
                "change_24h": audjpy_tick.get("change_pct_24h"),
                "change_basis": "BingX WebSocket · variação móvel 24h",
                "source": "BingX WebSocket",
                "source_symbol": audjpy_instrument,
                "source_timestamp": datetime.fromtimestamp(float(audjpy_tick.get("received_at")), timezone.utc).isoformat(),
                "age_seconds": audjpy_age,
                "is_realtime": True,
                "market_type": "Perpétuo sintético Forex",
            })
        elif spec["key"] == "AUDJPY" and audjpy_rest:
            quote = dict(quote)
            quote.update({
                "price": audjpy_rest.get("price"),
                "change_24h": audjpy_rest.get("change_pct_24h"),
                "change_basis": "BingX REST · variação móvel 24h",
                "source": f"{audjpy_rest.get('exchange') or 'BingX'} REST fallback",
                "source_symbol": audjpy_rest.get("instrument") or audjpy_instrument,
                "age_seconds": audjpy_rest.get("age_seconds"),
                "is_realtime": False,
                "market_type": audjpy_rest.get("market_type") or "Índice Forex perpétuo",
            })
        resolved[spec["key"]] = quote
    inverse_brlusd = _resumo_inverse_fx_quote(
        resolved.get("USDTBRL"), symbol="BRLUSD", name="BRL/USD"
    )
    if inverse_brlusd:
        resolved["BRLUSD"] = inverse_brlusd
    crypto_quotes = resolve_summary_crypto_quotes(hub.latest_quotes())
    if len(crypto_quotes) < len(RESUMO_CRYPTO_KEYS):
        try:
            fallback = _fetch_resumo_crypto_rest_cached() or {}
            crypto_quotes = resolve_summary_crypto_quotes(
                hub.latest_quotes(), fallback.get("quotes") or []
            )
        except Exception:
            pass
    for asset in RESUMO_CRYPTO_KEYS:
        resolved[asset] = crypto_quotes.get(asset) or {}
    tech_quotes = resolve_summary_tech_quotes(latest)
    for asset in RESUMO_TECH_KEYS:
        resolved[asset] = tech_quotes.get(asset) or {}
    fx_quotes = resolve_summary_fx_quotes(latest)
    for asset in RESUMO_FX_KEYS:
        resolved[asset] = fx_quotes.get(asset) or {}
    resolved["PBR"] = resolve_summary_brazil_quotes(hub.latest_quotes()).get("PBR") or {}
    resolved["VIX"] = {}
    return resolved, global_data


def _render_resumo_day_calendar_brief(events, today, now, global_data):
    from execution.macro_calendar_ai import interpret_event

    history_state_key = "resumo_calendar_scenario_history"
    scenario_history = st.session_state.get(history_state_key)
    if not isinstance(scenario_history, list):
        try:
            stored_history = fetch_app_state_cached("summary_calendar_scenario_history")
        except Exception:
            stored_history = None
        scenario_history = stored_history if isinstance(stored_history, list) else []
        st.session_state[history_state_key] = scenario_history

    try:
        from execution.summary_calendar import (
            apply_summary_calendar_scenario_history,
            summary_calendar_country,
            summary_calendar_event_id,
            summary_calendar_has_actual,
            summary_calendar_impact,
            summary_day_calendar_brief,
            update_summary_calendar_scenario_history,
        )

        events = apply_summary_calendar_scenario_history(events, scenario_history)
        rows, counts = summary_day_calendar_brief(events, today, now)
    except (ImportError, AttributeError):
        def summary_calendar_country(event):
            currency = str(event.get("currency") or event.get("Currency") or "N/D").strip()
            country = str(event.get("country") or event.get("Country") or event.get("País") or "").strip()
            return currency.upper(), country or currency or "N/D"

        def summary_calendar_impact(event):
            value = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
            return "HIGH" if value in {"high", "alto"} else "MEDIUM" if value in {"medium", "medio", "médio"} else "LOW"

        def has_actual(event):
            value = next((event[key] for key in ("actual", "Atual", "realizado") if key in event and event[key] is not None), "")
            return str(value).strip().casefold() not in {"", "---", "--", "—", "-", "n/a", "na", "none", "null"}

        phases = {"past": [], "upcoming": [], "unknown": []}
        for event in events or []:
            raw_date = str(event.get("date") or event.get("Date") or event.get("datetime") or "")[:10]
            try:
                event_day = datetime.strptime(raw_date, "%Y-%m-%d").date()
            except ValueError:
                continue
            if event_day != today or summary_calendar_impact(event) not in {"HIGH", "MEDIUM"}:
                continue
            raw_time = str(event.get("time") or event.get("Hora") or "")[:5]
            try:
                event_at = datetime.strptime(f"{raw_date} {raw_time}", "%Y-%m-%d %H:%M").replace(tzinfo=now.tzinfo)
            except ValueError:
                event_at = None
            if has_actual(event):
                phase, state = "past", "DIVULGADO"
            elif event_at is None:
                phase, state = "unknown", "HORÁRIO N/D"
            elif event_at <= now:
                phase, state = "past", "HORÁRIO PASSOU · RESULTADO PENDENTE"
            else:
                phase, state = "upcoming", "EM BREVE"
            phases[phase].append({"event": event, "phase": phase, "state": state, "event_at": event_at})

        tier = lambda row: 0 if summary_calendar_impact(row["event"]) == "HIGH" else 1
        past = sorted(phases["past"], key=lambda row: (tier(row), -(row["event_at"].timestamp() if row["event_at"] else 0)))
        upcoming = sorted(phases["upcoming"], key=lambda row: (tier(row), row["event_at"]))
        unknown = sorted(phases["unknown"], key=tier)
        rows = (
            sorted(past[:3], key=lambda row: row["event_at"] or now)
            + sorted(upcoming[:3], key=lambda row: row["event_at"])
            + unknown[:1]
        )
        counts = {
            "past": len(phases["past"]), "upcoming": len(phases["upcoming"]),
            "unknown": len(phases["unknown"]),
            "hidden": max(0, len(past) - 3) + max(0, len(upcoming) - 3) + max(0, len(unknown) - 1),
        }

        def summary_calendar_has_actual(event):
            return has_actual(event)

    st.markdown("#### Agenda econômica · hoje")
    st.caption(
        f"{counts['past']} divulgado(s)/passado(s) · {counts['upcoming']} próximo(s) · "
        "eventos de impacto alto e médio. Cenários são condicionais, não previsões."
    )
    if not rows:
        st.caption("Nenhum evento de alto ou médio impacto listado para hoje.")
        return

    history_changed = False
    captured_at = now.isoformat(timespec="seconds")

    def capture_scenario(event, reading, stage):
        nonlocal scenario_history, history_changed
        if not reading or not reading.get("asset_impacts"):
            return
        scenario_history, changed = update_summary_calendar_scenario_history(
            scenario_history,
            event,
            reading,
            stage=stage,
            captured_at=captured_at,
        )
        history_changed = history_changed or changed

    def field(event, *keys, default="—"):
        for key in keys:
            value = event.get(key)
            if value is not None and str(value).strip() not in {"", "---", "—", "-", "None"}:
                return str(value).strip()
        return default

    def ascii_text(value):
        return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().casefold()

    def directional_label(value, *, lower_is_up=False):
        text = ascii_text(value)
        up_terms = ("risk-on", "pressao de alta", "tende a subir", "suporte", "hawkish")
        down_terms = ("risk-off", "alivio", "tende a cair", "pressao de baixa", "dovish")
        if any(term in text for term in up_terms):
            return ("↓ possível" if lower_is_up else "↑ possível"), "down" if lower_is_up else "up"
        if any(term in text for term in down_terms):
            return ("↑ possível" if lower_is_up else "↓ possível"), "up" if lower_is_up else "down"
        return "misto / incerto", "flat"

    def scenario_chips(reading):
        impacts = reading.get("asset_impacts") or {}
        if not impacts:
            return ""
        rates_value = impacts.get("Juros", "")
        dxy_value = impacts.get("DXY", "")
        gold_basis = ascii_text(" ".join((reading.get("macro_shock", ""), dxy_value, rates_value)))
        if any(term in gold_basis for term in ("desinflacionario", "dovish", "alivio", "queda")):
            gold = ("↑ possível", "up")
        elif any(term in gold_basis for term in ("inflacionario", "hawkish", "subir", "pressao de alta")):
            gold = ("↓ possível", "down")
        else:
            gold = ("misto / incerto", "flat")
        scenarios = (
            ("DXY", directional_label(dxy_value)),
            ("Treasuries · yields", directional_label(rates_value)),
            ("Ouro", gold),
            ("S&P 500", directional_label(impacts.get("S&P 500"))),
        )
        return "<div class='resumo-day-cal-scenarios'>" + "".join(
            f"<span class='{tone}'><b>{html.escape(name)}</b> {html.escape(label)}</span>"
            for name, (label, tone) in scenarios
        ) + "</div>"

    def scenario_section(title, reading):
        chips = scenario_chips(reading)
        if not chips:
            return ""
        return f"<small class='resumo-day-cal-scenario-title'>{html.escape(title)}</small>{chips}"

    cards = []
    for row in rows:
        event = row["event"]
        actual_exists = summary_calendar_has_actual(event)
        actual = field(event, "actual", "Atual", "realizado")
        forecast = field(event, "forecast", "consensus", "consenso", "projection", "Projeção", "Projecao")
        previous = field(event, "previous", "Anterior")
        label = field(event, "event", "Evento", "name", "title", default="Evento macro")
        currency, _ = summary_calendar_country(event)
        impact = summary_calendar_impact(event)
        impact_label = "ALTO" if impact == "HIGH" else "MÉDIO"
        time_label = row["event_at"].strftime("%H:%M") if row["event_at"] else "horário n/d"
        status_class = "released" if actual_exists else "upcoming" if row["phase"] == "upcoming" else "pending"

        if actual_exists:
            try:
                reading = interpret_event(event, global_data=global_data)
            except Exception:
                reading = {}
            capture_scenario(event, reading, "post")
            surprise = str(reading.get("surprise_label") or "comparação indisponível")
            source = field(event, "source", "fonte", default="Fonte não informada")
            refreshed_at = field(event, "summary_refreshed_at", default="")
            refreshed_label = ""
            if refreshed_at:
                try:
                    refreshed_dt = datetime.fromisoformat(refreshed_at.replace("Z", "+00:00"))
                    if refreshed_dt.tzinfo is None:
                        refreshed_dt = refreshed_dt.replace(tzinfo=now.tzinfo)
                    refreshed_label = f" · consultado {refreshed_dt.astimezone(now.tzinfo).strftime('%H:%M')} BRT"
                except (TypeError, ValueError):
                    refreshed_label = ""
            result_html = (
                "<div class='resumo-day-cal-outcome'>"
                f"<span class='actual'><small>ATUAL</small><b>{html.escape(actual)}</b></span>"
                f"<span><small>CONSENSO</small><b>{html.escape(forecast)}</b></span>"
                f"<span><small>ANTERIOR</small><b>{html.escape(previous)}</b></span>"
                f"<strong>SURPRESA · {html.escape(surprise)}</strong></div>"
                f"<small class='resumo-day-cal-source'>{html.escape(source)}{html.escape(refreshed_label)}</small>"
            )
            entry = next((item for item in scenario_history if item.get("event_id") == summary_calendar_event_id(event)), {})
            pre_reading = entry.get("pre") if isinstance(entry, dict) else None
            scenario_html = scenario_section("ANTES · CENÁRIO CONDICIONAL", pre_reading or {})
            scenario_html += scenario_section("APÓS · RAMO DO DADO REAL", reading)
            if not pre_reading:
                scenario_html = scenario_section("APÓS · RAMO DO DADO REAL", reading)
                scenario_html += "<small class='resumo-day-cal-scenario-missing'>Pré-evento não registrado para este evento.</small>"
        elif row["phase"] == "upcoming":
            result_html = (
                f"<small class='resumo-day-cal-result'>Em breve · consenso {html.escape(forecast)} · "
                f"anterior {html.escape(previous)} · aguardando dado real</small>"
            )
            try:
                reading = interpret_event(event, global_data=global_data) if forecast != "—" and previous != "—" else {}
            except Exception:
                reading = {}
            capture_scenario(event, reading, "pre")
            scenario_html = scenario_section("ANTES · CENÁRIO CONDICIONAL", reading)
        else:
            result_html = (
                f"<small class='resumo-day-cal-result'>Horário passou · dado atual aguardando feed · "
                f"consenso {html.escape(forecast)}</small>"
            )
            scenario_html = "<small class='resumo-day-cal-scenario-missing'>Pós-evento aguardando valor real para selecionar o cenário.</small>"

        cards.append(
            "<article class='resumo-day-cal-event'>"
            f"<div class='resumo-day-cal-meta'><span class='resumo-day-cal-state {status_class}'>{html.escape(row['state'])}</span>"
            f"<span>{html.escape(time_label)} · {html.escape(currency)} · {impact_label}</span></div>"
            f"<b>{html.escape(label)}</b>{result_html}"
            f"{scenario_html}</article>"
        )

    if history_changed:
        st.session_state[history_state_key] = scenario_history
        try:
            saved, error = sync_app_state_value("summary_calendar_scenario_history", scenario_history)
            if not saved:
                print(f"[WARN] Summary calendar scenario history not persisted: {error}")
        except Exception as exc:
            print(f"[WARN] Summary calendar scenario history not persisted: {exc}")

    hidden = counts["hidden"]
    st.markdown("""
    <style>
      .resumo-day-cal-event{padding:6px 0;border-bottom:1px solid #202b38}
      .resumo-day-cal-meta{display:flex;justify-content:space-between;align-items:center;gap:6px;color:#8796a8;font-size:.52rem}
      .resumo-day-cal-state{font-size:.49rem;font-weight:850}
      .resumo-day-cal-state.released{color:#48c9a0}.resumo-day-cal-state.upcoming{color:#58b9df}.resumo-day-cal-state.pending{color:#f0bd58}
      .resumo-day-cal-event>b{display:block;color:#e8eef5;font-size:.64rem;line-height:1.25;margin-top:2px}
      .resumo-day-cal-result{display:block;color:#aab6c4;font-size:.53rem;line-height:1.3;margin-top:2px}
      .resumo-day-cal-outcome{display:flex;flex-wrap:wrap;align-items:stretch;gap:4px;margin-top:4px}
      .resumo-day-cal-outcome>span{display:flex;align-items:center;gap:4px;background:#121b25;border:1px solid #263442;padding:2px 5px}
      .resumo-day-cal-outcome>span.actual{border-color:#2c8b68;background:#10251f}
      .resumo-day-cal-outcome>span small{font-size:.43rem;color:#9aa9b9;font-weight:800}
      .resumo-day-cal-outcome>span b{font-size:.56rem;color:#f0f4f8}
      .resumo-day-cal-outcome>span.actual b{font-size:.68rem;color:#f5fff9}
      .resumo-day-cal-outcome>strong{align-self:center;color:#f0bd58;font-size:.49rem}
      .resumo-day-cal-source{display:block;color:#7f8d9d;font-size:.44rem;margin-top:2px}
      .resumo-day-cal-scenario-title{display:block;color:#8190a2;font-size:.46rem;font-weight:800;margin-top:4px}
      .resumo-day-cal-scenario-missing{display:block;color:#8996a6;font-size:.47rem;margin-top:3px}
      .resumo-day-cal-scenarios{display:flex;flex-wrap:wrap;gap:4px;margin-top:3px}
      .resumo-day-cal-scenarios span{font-size:.48rem;color:#bac5d1;background:#141c25;padding:2px 4px;border-left:2px solid #f4c95d}
      .resumo-day-cal-scenarios span.up{border-color:#28c58a}.resumo-day-cal-scenarios span.down{border-color:#f05d68}
      .resumo-day-cal-scenarios b{color:#e7edf4}
    </style>
    """, unsafe_allow_html=True)
    st.markdown("".join(cards), unsafe_allow_html=True)
    if hidden:
        st.caption(f"Mais {hidden} evento(s) importante(s) de hoje no calendário completo abaixo.")


def _render_resumo_stock_heatmaps():
    heatmap_height = 500

    def widget_markup(data_source):
        config = json.dumps({
            "exchanges": [],
            "dataSource": data_source,
            "grouping": "sector",
            "blockSize": "market_cap_basic",
            "blockColor": "change",
            "locale": "br",
            "symbolUrl": "",
            "colorTheme": "dark",
            "hasTopBar": False,
            "isDataSetEnabled": False,
            "isZoomEnabled": True,
            "hasSymbolTooltip": True,
            "isMonoSize": False,
            "width": "100%",
            "height": heatmap_height,
        })
        return f"""
        <div class="tradingview-widget-container" style="height:{heatmap_height}px;width:100%;margin:0 0 4px;">
          <div class="tradingview-widget-container__widget" style="height:calc(100% - 22px);width:100%;"></div>
          <div class="tradingview-widget-copyright" style="font-size:10px;color:#7f8c9b;padding-top:2px;">
            <a href="https://www.tradingview.com/heatmap/stock/" rel="noopener nofollow" target="_blank" style="color:#7f8c9b;">Stock Heatmap</a> by TradingView
          </div>
          <script type="text/javascript" src="https://s3.tradingview.com/external-embedding/embed-widget-stock-heatmap.js" async>
            {config}
          </script>
        </div>
        """

    components.html(widget_markup("SPX500"), height=heatmap_height + 8, scrolling=False)
    components.html(
        widget_markup("AllBR"),
        height=heatmap_height + 8,
        scrolling=False,
    )


@st.fragment(run_every=10)
def render_resumo_daily_analysis(calendar_events=None, calendar_today=None):
    """Terminal-style cross-asset briefing with compact headline context."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    quotes, global_snapshot = _resumo_focus_snapshot()
    now = datetime.now(ZoneInfo("America/Sao_Paulo"))
    calendar_today = calendar_today or now.date()
    calendar_events = _refresh_resumo_calendar_events(calendar_events)
    changes = {}
    for spec in RESUMO_FOCUS_ASSETS:
        key, label, kind = spec["key"], spec["label"], spec["kind"]
        quote = quotes.get(key) or {}
        try:
            price = float(quote.get("price"))
            if not math.isfinite(price) or price <= 0:
                price = None
        except (TypeError, ValueError, OverflowError):
            price = None
        try:
            reference = float(quote.get("prev_close") or quote.get("previous_close"))
            if not math.isfinite(reference) or reference <= 0:
                reference = None
        except (TypeError, ValueError, OverflowError):
            reference = None
        basis = "Fechamento anterior" if reference is not None else "Sem fechamento anterior no snapshot"
        if quote.get("change_basis") == "exchange_rolling_24h":
            pct_24h = quote.get("change_24h") if quote.get("change_24h") is not None else quote.get("change")
            try:
                pct_24h = float(pct_24h)
                if price is not None and 1 + pct_24h / 100 > 0:
                    reference = price / (1 + pct_24h / 100)
                    basis = "Base móvel 24h · WebSocket"
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                pass
        if key == "AUDJPY" and reference is None and price is not None and quote.get("change_24h") is not None:
            try:
                pct_24h = float(quote["change_24h"])
                reference = price / (1 + pct_24h / 100) if 1 + pct_24h / 100 > 0 else None
                basis = "Base móvel 24h · sem fechamento oficial"
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                reference = None
        delta = price - reference if price is not None and reference is not None else None
        pct = (delta / reference * 100) if delta is not None and reference else None
        changes[key] = {"price": price, "reference": reference, "delta": delta, "pct": pct, "kind": kind, "basis": basis}
        _, freshness_state = quote_freshness_label(quote) if quote else ("Sem dado", "missing")
        source = str(quote.get("source") or "Fonte indisponível")
        age = quote.get("age_seconds")
        try:
            age_label = f"{int(float(age))}s" if age is not None else "idade n/d"
        except (TypeError, ValueError, OverflowError):
            age_label = "idade n/d"
        if key == "AUDJPY" and price is not None and not quote.get("is_realtime"):
            source = "Sem WebSocket no motor global"
        changes[key].update({
            "source": source,
            "age_label": age_label,
            "freshness": freshness_state,
            "label": label,
            "instrument": quote.get("instrument") or quote.get("source_symbol") or key,
            "market_type": quote.get("market_type") or quote.get("instrument_type") or "mercado à vista/índice",
            "mapping_note": quote.get("mapping_note") or "",
        })

    available_live = sum(bool((quotes.get(spec["key"]) or {}).get("is_realtime")) for spec in RESUMO_FOCUS_ASSETS)
    spx = changes["SPX"]["pct"]
    dxy = changes["DXY"]["pct"]
    usdtbrl = changes["USDTBRL"]["pct"]
    brlusd = changes["BRLUSD"]["pct"]
    audjpy = changes["AUDJPY"]["pct"]
    ewz = changes["EWZ"]["pct"]
    gold = changes["GOLD"]["pct"]
    brent = changes["BRENT"]["pct"]
    wti = changes["WTI"]["pct"]
    crypto_values = [(key, changes[key]["pct"]) for key in RESUMO_CRYPTO_KEYS if changes[key]["pct"] is not None]
    crypto_gainers = sum(value > 0 for _, value in crypto_values)
    crypto_losers = sum(value < 0 for _, value in crypto_values)
    if crypto_values:
        crypto_leader = max(crypto_values, key=lambda item: item[1])
        crypto_laggard = min(crypto_values, key=lambda item: item[1])
        crypto_summary = f"{crypto_gainers} em alta · {crypto_losers} em queda na janela de 24h"
        crypto_detail = (
            f"Destaques: {changes[crypto_leader[0]]['label']} {crypto_leader[1]:+.2f}% · "
            f"{changes[crypto_laggard[0]]['label']} {crypto_laggard[1]:+.2f}% · "
            f"cobertura {len(crypto_values)}/{len(RESUMO_CRYPTO_KEYS)}"
        )
    else:
        crypto_summary = "Cotações cripto aguardando atualização"
        crypto_detail = f"Sem variação 24h disponível · cobertura 0/{len(RESUMO_CRYPTO_KEYS)}"
    tech_values = [(key, changes[key]["pct"]) for key in RESUMO_TECH_KEYS if changes[key]["pct"] is not None]
    tech_gainers = sum(value > 0 for _, value in tech_values)
    tech_losers = sum(value < 0 for _, value in tech_values)
    if tech_values:
        tech_leader = max(tech_values, key=lambda item: item[1])
        tech_laggard = min(tech_values, key=lambda item: item[1])
        tech_summary = (
            "Predomínio de altas" if tech_gainers > tech_losers else
            "Predomínio de baixas" if tech_losers > tech_gainers else
            "Movimento dividido"
        )
        tech_detail = (
            f"Amplitude {tech_gainers} em alta / {tech_losers} em queda · "
            f"destaque {changes[tech_leader[0]]['label']} {tech_leader[1]:+.2f}% · "
            f"menor {changes[tech_laggard[0]]['label']} {tech_laggard[1]:+.2f}% · "
            f"cobertura {len(tech_values)}/{len(RESUMO_TECH_KEYS)} · base 24h"
        )
    else:
        tech_summary = "Aguardando ticks frescos da Hyperliquid"
        tech_detail = f"Sem variação disponível · cobertura 0/{len(RESUMO_TECH_KEYS)} · base 24h"
    yield_moves = [changes[key]["delta"] * 100 for key in ("US02Y", "US10Y", "US30Y") if changes[key]["delta"] is not None]

    def quote_line(key):
        item = changes[key]
        if item["price"] is None:
            return f"**{item['label']}** · cotação indisponível."
        if item["reference"] is None:
            movement_text = "sem referência de fechamento comparável"
        elif item["kind"] == "yield":
            delta_bps = item["delta"] * 100
            movement_text = f"yield {('em alta' if delta_bps > 0 else 'cedendo' if delta_bps < 0 else 'estável')} {abs(delta_bps):.1f} bps"
        else:
            movement_text = f"{('positivo' if item['pct'] > 0 else 'negativo' if item['pct'] < 0 else 'estável')} {item['pct']:+.2f}%"
        price_text = f"{item['price']:.3f}%" if item["kind"] == "yield" else f"{item['price']:,.4f}" if item['price'] < 100 else f"{item['price']:,.2f}"
        reference_text = f"{item['reference']:.3f}%" if item["kind"] == "yield" and item["reference"] is not None else f"{item['reference']:.4f}" if key == "6L" and item["reference"] is not None else f"{item['reference']:,.4f}" if item["reference"] is not None and item["reference"] < 100 else f"{item['reference']:,.2f}" if item["reference"] is not None else "—"
        reference_label = "base móvel 24h" if "móvel" in item["basis"] else "fechamento"
        provenance = f"{item['source']}, {item['age_label']}, {item['freshness']}"
        if (quote.get("instrument_type") == "synthetic_perpetual"
                or "perpétuo" in str(quote.get("market_type", "")).lower()):
            provenance += "; perpétuo sintético/proxy"
        return f"**{item['label']}** {movement_text}; atual {price_text} vs. {reference_label} {reference_text}. _{provenance}_"

    def movement_label(keys, threshold_attention, threshold_strong, *, yields=False):
        values = [
            item["delta"] * 100 if yields and item["delta"] is not None else item["pct"]
            for key in keys
            for item in (changes[key],)
        ]
        return classify_group_movement(
            values,
            threshold_attention=threshold_attention,
            threshold_strong=threshold_strong,
        )

    def move_compact(key):
        item = changes[key]
        if item["price"] is None or item["reference"] is None or item["delta"] is None:
            return f"{item['label']} n/d"
        if item["kind"] == "yield":
            return f"{item['label']} {item['delta'] * 100:+.1f} bps"
        return f"{item['label']} {item['pct']:+.2f}%"

    day_col, cross_col = st.columns([0.95, 1.15], gap="medium")
    with day_col:
        st.markdown("### Análise do dia")
        st.caption(f"{now.strftime('%d/%m %H:%M BRT')} · comparação com fechamento anterior quando disponível")

        if yield_moves and all(value > 0 for value in yield_moves):
            rates_summary = "Yields em alta nos vértices disponíveis"
        elif yield_moves and all(value < 0 for value in yield_moves):
            rates_summary = "Yields em queda nos vértices disponíveis"
        elif yield_moves:
            rates_summary = "Curva com movimentos divergentes"
        else:
            rates_summary = "Variação de juros indisponível"
        if spx is not None and dxy is not None:
            risk_summary = "Ações firmes e dólar cedendo" if spx > 0 and dxy < 0 else "Ações pressionadas e dólar firme" if spx < 0 and dxy > 0 else "Ações e dólar sem confirmação entre si"
        else:
            risk_summary = "Relação entre ações e dólar incompleta"
        if ewz is not None and brlusd is not None:
            brazil_summary = "EWZ e BRL/USD alinhados" if (ewz > 0 and brlusd > 0) or (ewz < 0 and brlusd < 0) else "EWZ e BRL/USD divergem"
        else:
            brazil_summary = "Leitura de Brasil incompleta"
        pbr_pct = changes["PBR"]["pct"]
        if pbr_pct is not None:
            pbr_direction = (
                "PBR ADR em alta forte" if pbr_pct >= 1.25 else
                "PBR ADR em alta" if pbr_pct > 0 else
                "PBR ADR em queda forte" if pbr_pct <= -1.25 else
                "PBR ADR em queda" if pbr_pct < 0 else
                "PBR ADR estável"
            )
            brazil_summary = f"{brazil_summary} · {pbr_direction}"
        usdjpy = changes["USDJPY"]["pct"]
        if usdjpy is None:
            fx_summary = "USD/JPY aguarda tick fresco; leitura de câmbio incompleta"
        elif usdjpy > 0:
            fx_summary = "USD ganha terreno frente ao iene no recorte"
        elif usdjpy < 0:
            fx_summary = "Iene ganha terreno frente ao USD no recorte"
        else:
            fx_summary = "USD/JPY estável no recorte"
        risk_detail = (
            f"{move_compact('SPX')} · {move_compact('DXY')} · "
            + ("VIX sem feed WebSocket ao vivo" if changes["VIX"]["price"] is None else move_compact("VIX"))
        )

        brief_rows = [
            ("RISCO GLOBAL", risk_summary, risk_detail, movement_label(("SPX", "DXY"), 0.5, 1.0)),
            ("JUROS EUA", rates_summary, " · ".join(move_compact(key) for key in ("US02Y", "US10Y", "US30Y")), movement_label(("US02Y", "US10Y", "US30Y"), 3, 8, yields=True)),
            ("DÓLAR & FX", fx_summary, " · ".join(move_compact(key) for key in ("DXY", "EURUSD", "AUDJPY", "USDJPY")), movement_label(("DXY", "EURUSD", "AUDJPY", "USDJPY"), 0.35, 0.9)),
            ("AÇÕES EUA · 8 TECH", tech_summary, tech_detail, movement_label(RESUMO_TECH_KEYS, 1.5, 4.0)),
            ("BRASIL", brazil_summary, " · ".join(move_compact(key) for key in ("EWZ", "PBR", "BRLUSD", "USDTBRL")), movement_label(("EWZ", "PBR", "BRLUSD"), 0.5, 1.25)),
            ("CRIPTO · 24H", crypto_summary, crypto_detail, movement_label(RESUMO_CRYPTO_KEYS, 3, 6)),
            ("COMMODITIES", "Ouro e petróleo: movimento do recorte", " · ".join(move_compact(key) for key in ("GOLD", "BRENT", "WTI")), movement_label(("GOLD", "BRENT", "WTI"), 0.7, 1.5)),
        ]

        def brief_status_class(status):
            if status.startswith("ALTA"):
                return "up"
            if status.startswith("QUEDA"):
                return "down"
            if status == "MISTA":
                return "mixed"
            if status == "ESTÁVEL":
                return "quiet"
            return "unknown"

        brief_html = "".join(
            "<article class='resumo-day-brief'>"
            f"<div><b>{html.escape(title)}</b><span class='{brief_status_class(status)}'>{html.escape(status)}</span></div>"
            f"<strong>{html.escape(summary)}</strong><small>{html.escape(detail)}</small></article>"
            for title, summary, detail, status in brief_rows
        )
        st.markdown("""
        <style>
          .resumo-day-brief{padding:7px 0;border-bottom:1px solid #26313e}
          .resumo-day-brief>div{display:flex;justify-content:space-between;gap:7px;align-items:center}
          .resumo-day-brief b{font-size:.57rem;color:#8fa0b3}
          .resumo-day-brief span{font-size:.49rem;font-weight:850;white-space:nowrap}
          .resumo-day-brief span.up{color:#48c9a0}.resumo-day-brief span.down{color:#f06470}.resumo-day-brief span.mixed{color:#f0bd58}.resumo-day-brief span.quiet{color:#94a3b8}
          .resumo-day-brief span.unknown{color:#94a3b8}
          .resumo-day-brief strong{display:block;color:#e8eef5;font-size:.69rem;line-height:1.3;margin-top:3px}
          .resumo-day-brief small{display:block;color:#9aa9b9;font-size:.57rem;line-height:1.35;margin-top:3px}
          .resumo-day-headline{padding:6px 0;border-bottom:1px solid #202b38}
          .resumo-day-headline b{display:block;color:#e2eaf2;font-size:.65rem;line-height:1.3}
          .resumo-day-headline span{display:block;color:#98a7b7;font-size:.57rem;line-height:1.35;margin-top:3px}
        </style>
        """, unsafe_allow_html=True)
        st.markdown(brief_html, unsafe_allow_html=True)

        st.markdown("#### Manchetes que dão contexto")
        try:
            macro_hub = get_macro_news_hub_cached("macro_news_hub_v1") or {}
            from execution.news_macro_hub import translate_macro_news_items

            macro_items = translate_macro_news_items((macro_hub.get("items") or [])[:8])
            if macro_items:
                for item in macro_items[:4]:
                    title = str(item.get("title_pt") or item.get("title") or "Manchete")
                    summary = textwrap.shorten(" ".join(str(item.get("summary_pt") or item.get("summary") or "Resumo indisponível.").split()), width=145, placeholder="…")
                    st.markdown(
                        f"<div class='resumo-day-headline'><b>{html.escape(title)}</b><span>{html.escape(summary)}</span></div>",
                        unsafe_allow_html=True,
                    )
            else:
                st.caption("Sem manchetes disponíveis no mural neste momento.")
        except Exception as exc:
            st.caption(f"Manchetes indisponíveis: {type(exc).__name__}")

        _render_resumo_day_calendar_brief(calendar_events, calendar_today, now, global_snapshot)

        with st.expander("Detalhes, bases e fontes por ativo", expanded=False):
            for title, keys in (
                ("Juros EUA", ("US02Y", "US10Y", "US30Y")),
                ("Dólar e FX", ("DXY", "EURUSD", "AUDJPY")),
                ("Ações EUA", ("SPX",)),
                ("Volatilidade", ("VIX",)),
                ("Tecnologia · Hyperliquid 24h", RESUMO_TECH_KEYS),
                ("FX · BingX 24h", RESUMO_FX_KEYS),
                ("Brasil e real", ("EWZ", "PBR", "BRLUSD", "USDTBRL")),
                ("Cripto · base móvel 24h", RESUMO_CRYPTO_KEYS),
                ("Commodities", ("GOLD", "BRENT", "WTI")),
            ):
                st.markdown(f"**{title}**  \n" + "  \n".join(quote_line(key) for key in keys))
            if dxy is not None and changes["EURUSD"]["pct"] is not None:
                inverse = dxy > 0 and changes["EURUSD"]["pct"] < 0 or dxy < 0 and changes["EURUSD"]["pct"] > 0
                st.caption(f"DXY e EUR/USD {'confirmam a relação inversa observada' if inverse else 'divergem da relação inversa típica'}; associação não é causalidade.")
            if brlusd is not None and usdtbrl is not None:
                coherent = (brlusd > 0 and usdtbrl < 0) or (brlusd < 0 and usdtbrl > 0)
                st.caption(f"BRL/USD e USDT/BRL {'mantêm relação inversa' if coherent else 'não confirmam relação inversa no recorte'}; BRL/USD é o inverso derivado da cotação USDT/BRL.")
            if ewz is not None and brlusd is not None:
                confirmation = (ewz > 0 and brlusd > 0) or (ewz < 0 and brlusd < 0)
                st.caption(f"EWZ e BRL/USD {'estão alinhados' if confirmation else 'divergem'} no recorte; sessões e instrumentos não são idênticos.")
            if changes["PBR"]["price"] is not None:
                st.caption("PBR é ADR de Petrobras negociado em USD via perpétuo BingX; serve como proxy ao vivo, não como cotação de PETR4 na B3.")
            if gold is not None or brent is not None or wti is not None:
                st.caption("Movimentos de ouro e petróleo não identificam, isoladamente, causa nem direção futura.")
            st.caption(f"WebSocket fresco: {available_live}/{len(RESUMO_FOCUS_ASSETS)} ativos. Perpétuos sintéticos são proxies, não cotações oficiais à vista.")

        _render_resumo_week_calendar_3d(calendar_events)

    with cross_col:
        from execution.summary_cross_asset_map import build_cross_asset_figure, build_cross_asset_rows

        cross_asset_classes = (
            ("Cripto", RESUMO_CRYPTO_KEYS),
            ("Tecnologia", RESUMO_TECH_KEYS),
            ("Índices", ("SPX",)),
            ("FX", ("DXY", "EURUSD", "AUDJPY", "USDJPY")),
            ("Brasil", ("EWZ", "PBR", "BRLUSD", "USDTBRL")),
            ("Treasuries", ("US02Y", "US10Y", "US30Y")),
            ("Commodities", ("GOLD", "BRENT", "WTI")),
            ("Volatilidade", ("VIX",)),
        )
        cross_asset_rows = build_cross_asset_rows(changes, cross_asset_classes)
        if cross_asset_rows:
            cross_asset_fig = build_cross_asset_figure(cross_asset_rows, "Todas")
            st.plotly_chart(
                cross_asset_fig,
                use_container_width=True,
                config={"displayModeBar": True, "displaylogo": False, "scrollZoom": True},
                key="resumo_cross_asset_map_3d",
            )
        else:
            st.info("Mapa Cross-Asset aguardando movimentos com referência disponível.")
        _render_resumo_stock_heatmaps()

        fig = make_subplots(
            rows=4, cols=1, shared_xaxes=False, vertical_spacing=0.10,
            subplot_titles=("Mercados tradicionais · variação %", "Cripto · variação móvel 24h", "Tecnologia · Hyperliquid · variação 24h", "Treasuries · variação em bps"),
        )
        price_keys = ("SPX", "DXY", "EURUSD", "AUDJPY", "USDJPY", "EWZ", "PBR", "BRLUSD", "USDTBRL", "GOLD", "BRENT", "WTI", "VIX")
        yield_keys = ("US02Y", "US10Y", "US30Y")
        bar_colors = {"positive": "#20C997", "negative": "#F05D68", "neutral": "#8B98A8"}

        def add_move_bars(keys, row, yield_axis=False):
            labels, values, colors, custom = [], [], [], []
            for key in keys:
                item = changes[key]
                raw_value = item["delta"] * 100 if yield_axis and item["delta"] is not None else item["pct"]
                if raw_value is None:
                    continue
                quote = quotes.get(key) or {}
                labels.append(item["label"])
                values.append(raw_value)
                colors.append(bar_colors["positive"] if raw_value > 0 else bar_colors["negative"] if raw_value < 0 else bar_colors["neutral"])
                custom.append([
                    f"{item['price']:.3f}%" if item["kind"] == "yield" else f"{item['price']:,.4f}" if key == "6L" else f"{item['price']:,.4f}" if item["price"] < 100 else f"{item['price']:,.2f}",
                    f"{item['reference']:.3f}%" if yield_axis and item["reference"] is not None else f"{item['reference']:,.4f}" if item["reference"] is not None else "indisponível",
                    item["source"], item["age_label"], item["basis"],
                    quote.get("market_type") or "mercado à vista/índice",
                    quote.get("mapping_note") or "",
                ])
            if not values:
                return
            value_fmt = "%{x:+.1f} bps" if yield_axis else "%{x:+.2f}%"
            hover = (
                f"<b>%{{y}}</b><br>Variação: {value_fmt}<br>Atual: %{{customdata[0]}}"
                "<br>Referência: %{customdata[1]}<br>Fonte: %{customdata[2]}"
                "<br>Idade: %{customdata[3]}<br>Base: %{customdata[4]}"
                "<br>Instrumento: %{customdata[5]}<br>%{customdata[6]}<extra></extra>"
            )
            fig.add_trace(go.Bar(
                x=values, y=labels, orientation="h", marker_color=colors,
                customdata=custom, text=[f"{value:+.1f}" if yield_axis else f"{value:+.2f}%" for value in values],
                textposition="outside", cliponaxis=False, hovertemplate=hover,
                showlegend=False,
            ), row=row, col=1)

        add_move_bars(price_keys, 1)
        add_move_bars(RESUMO_CRYPTO_KEYS, 2)
        add_move_bars(RESUMO_TECH_KEYS, 3)
        add_move_bars(yield_keys, 4, yield_axis=True)
        for row in (1, 2, 3, 4):
            fig.add_vline(x=0, line_color="#64748B", line_dash="dot", line_width=1, row=row, col=1)
        fig.update_layout(
            template="plotly_dark", height=850, margin={"l": 8, "r": 34, "t": 48, "b": 8},
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0d1219",
            bargap=0.34, showlegend=False, hoverlabel={"bgcolor": "#111923", "font_size": 12},
        )
        fig.update_xaxes(showgrid=True, gridcolor="#26313e", zeroline=False, row=1, col=1, title_text="Variação (%)")
        fig.update_xaxes(showgrid=True, gridcolor="#26313e", zeroline=False, row=2, col=1, title_text="Variação 24h (%)")
        fig.update_xaxes(showgrid=True, gridcolor="#26313e", zeroline=False, row=3, col=1, title_text="Variação 24h (%)")
        fig.update_xaxes(showgrid=True, gridcolor="#26313e", zeroline=False, row=4, col=1, title_text="Pontos-base")
        fig.update_yaxes(showgrid=False, autorange="reversed", row=1, col=1)
        fig.update_yaxes(showgrid=False, autorange="reversed", row=2, col=1)
        fig.update_yaxes(showgrid=False, autorange="reversed", row=3, col=1)
        fig.update_yaxes(showgrid=False, autorange="reversed", row=4, col=1)
        fig.update_annotations(font={"size": 12, "color": "#C7D2E0"})
        with st.expander("Leitura cruzada · histogramas", expanded=False):
            if fig.data:
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False}, key="resumo_cross_asset_histogram")
            else:
                st.info("Histograma aguardando cotações com referência disponível.")


@st.cache_data(ttl=20, show_spinner=False)
def _fetch_resumo_crypto_rest_cached():
    from execution.cryptodash import fetch_cryptodash_quotes
    from execution.summary_crypto_quotes import SUMMARY_CRYPTO_ASSETS

    return fetch_cryptodash_quotes(assets=list(SUMMARY_CRYPTO_ASSETS))


@st.fragment(run_every=5)
def render_resumo_crypto_panel():
    st.markdown("#### Regime cripto e dados on-chain")
    st.markdown("""
    <style>
      .resumo-crypto-intel{border:1px solid #293748;border-radius:6px;background:#0d131b;padding:13px;margin:8px 0}
      .resumo-crypto-action{font-size:.88rem;font-weight:900;color:#f3c969}
      .resumo-crypto-regime{color:#e6edf5;font-weight:750;margin-top:4px}
      .resumo-crypto-muted{color:#91a0b2;font-size:.72rem;line-height:1.45;margin-top:5px}
    </style>
    """, unsafe_allow_html=True)
    onchain_key = "resumo_onchain_payload"
    if st.button("Carregar regime cripto e on-chain do BTC", key="resumo_load_onchain", type="secondary"):
        with st.spinner("Atualizando regime e métricas on-chain..."):
            try:
                st.session_state[onchain_key] = load_crypto_terminal_payload(0)
                st.session_state["resumo_onchain_error"] = ""
            except Exception as exc:
                st.session_state["resumo_onchain_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    if st.session_state.get("resumo_onchain_error"):
        st.warning(f"Regime/on-chain indisponível: {st.session_state['resumo_onchain_error']}")
    payload = st.session_state.get(onchain_key)
    if payload:
        regime = payload.get("regime") or {}
        allocation = regime.get("allocation") or {}
        onchain = (payload.get("bgeometrics") or {}).get("data") or {}
        left, right = st.columns([1.05, 1.4], gap="medium")
        with left:
            st.markdown(
                "<div class='resumo-crypto-intel'>"
                f"<div class='resumo-crypto-action'>FILTRO DO MOTOR · {html.escape(str(allocation.get('action') or 'SEM LEITURA'))}</div>"
                f"<div class='resumo-crypto-regime'>{html.escape(str(regime.get('regime') or 'Regime indisponível'))} · {html.escape(str(regime.get('bias') or allocation.get('bias') or 'Viés indisponível'))}</div>"
                f"<div class='resumo-crypto-muted'>Score {html.escape(str(allocation.get('score', regime.get('score', '—'))))} / 100 · confiança {html.escape(str(regime.get('confidence', '—')))}%</div>"
                f"<div class='resumo-crypto-muted'>{html.escape(str(regime.get('summary') or allocation.get('reason') or 'Sem resumo do motor.'))}</div>"
                f"<div class='resumo-crypto-muted'>Motivo: {html.escape(str(allocation.get('reason') or '—'))} · Risco: {html.escape(str(allocation.get('risk_note') or '—'))}</div>"
                "</div>", unsafe_allow_html=True,
            )
        with right:
            st.markdown("**Bitcoin on-chain · BGeometrics**")
            realized = onchain.get("realized_price")
            balanced = onchain.get("balanced_price")
            realized_gap = onchain.get("realized_gap_pct")
            balanced_gap = onchain.get("balanced_gap_pct")
            onchain_cols = st.columns(4)
            onchain_cols[0].metric("Realized Price", f"${float(realized):,.0f}" if realized else "—", f"BTC vs. realizado {float(realized_gap):+.1f}%" if realized_gap is not None else None)
            onchain_cols[1].metric("Balanced Price", f"${float(balanced):,.0f}" if balanced else "—", f"BTC vs. balanced {float(balanced_gap):+.1f}%" if balanced_gap is not None else None)
            onchain_cols[2].metric("MVRV Z", f"{float(onchain['mvrv_z_score']):.2f}" if onchain.get("mvrv_z_score") is not None else "—")
            onchain_cols[3].metric("Fear & Greed", f"{float(onchain['fear_greed']):.0f}" if onchain.get("fear_greed") is not None else "—")
            st.caption(f"Dados on-chain diários · BGeometrics {onchain.get('date') or 'data n/d'} · não são sinal intradiário nem recomendação de compra/venda.")
        st.caption("A ação do motor é um filtro de ciclo/alocação já usado no Crypto Terminal; confirme preço, liquidez e risco antes de qualquer decisão.")
    else:
        st.caption("O regime e as métricas on-chain do BTC continuam sob demanda para evitar chamadas externas pesadas na abertura do Resumo.")


def _resumo_executive_value(assets, aliases, *, is_yield=False):
    quote = _resumo_match_quote(assets, aliases)
    if not quote:
        return {"quote": {}, "change": None, "label": "sem cotação", "source": "fonte indisponível"}
    try:
        price_raw = quote.get("price") or quote.get("regular_price") or quote.get("last_price")
        reference_raw = quote.get("prev_close") or quote.get("regular_prev_close") or quote.get("previous_close")
        price = float(price_raw)
        reference = float(reference_raw)
        delta = price - reference
        change = delta * 100 if is_yield else delta / reference * 100
        label = f"{change:+.1f} bps" if is_yield else f"{change:+.2f}%"
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        try:
            field = "change_bps" if is_yield else "change"
            fallback_change = quote.get(field)
            if fallback_change is None:
                fallback_change = quote.get("change_24h")
            change = float(fallback_change)
            label = f"{change:+.1f} bps*" if is_yield else f"{change:+.2f}%*"
        except (TypeError, ValueError, OverflowError):
            change, label = None, "sem variação comparável"
    return {"quote": quote, "change": change, "label": label}


def _render_resumo_executive_summary(global_data, all_quotes, events, now):
    from execution.summary_calendar import find_next_summary_event

    specs = {
        "SPX": (("^GSPC", "S&P 500", "SPX"), False),
        "US02Y": (("US02Y", "FRED:DGS2", "US 02Y (YIELD)", "US TREASURY 2Y"), True),
        "US10Y": (("US10Y", "^TNX", "US 10Y (YIELD)", "US TREASURY 10Y"), True),
        "US30Y": (("US30Y", "^TYX", "US 30Y (YIELD)", "US TREASURY 30Y"), True),
        "DXY": (("DX-Y.NYB", "DXY", "DXY (DÓLAR INDEX)"), False),
        "EURUSD": (("EURUSD=X", "EURUSD", "EUR/USD"), False),
        "AUDJPY": (("AUDJPY=X", "AUDJPY", "AUD/JPY"), False),
        "EWZ": (("EWZ", "EWZ (BRAZIL ETF)"), False),
        "USDTBRL": (("USDBRL", "USDTBRL", "USDT/BRL", "BRL=X", "USD/BRL", "USDBRL (COMERCIAL)"), False),
        "BTC": (("BTC-USD", "BTC", "BTCUSDT", "BITCOIN"), False),
        "GOLD": (("GC=F", "GOLD", "OURO"), False),
        "BRENT": (("BZ=F", "BRENT OIL", "BRENT"), False),
        "WTI": (("CL=F", "WTI OIL", "WTI"), False),
    }
    moves = {key: _resumo_executive_value(all_quotes, aliases, is_yield=is_yield) for key, (aliases, is_yield) in specs.items()}

    spx, dxy = moves["SPX"]["change"], moves["DXY"]["change"]
    if spx is not None and dxy is not None:
        global_read = "ações firmes, dólar global cedendo" if spx > 0 and dxy < 0 else "ações pressionadas, dólar global firme" if spx < 0 and dxy > 0 else "ações e dólar com sinais mistos"
    elif spx is not None:
        global_read = f"S&P 500 {moves['SPX']['label']}"
    else:
        global_read = "dados globais insuficientes"

    yield_values = [moves[key]["change"] for key in ("US02Y", "US10Y", "US30Y") if moves[key]["change"] is not None]
    if yield_values and all(value > 0 for value in yield_values):
        rates_read = "yields subindo nos vértices disponíveis"
    elif yield_values and all(value < 0 for value in yield_values):
        rates_read = "yields cedendo nos vértices disponíveis"
    elif yield_values:
        rates_read = "movimento divergente entre vértices"
    else:
        rates_read = "yields sem variação comparável"

    inverse_quote = _resumo_inverse_fx_quote(moves["USDTBRL"]["quote"], symbol="BRLUSD", name="BRL/USD")
    moves["BRLUSD"] = _resumo_executive_value([inverse_quote] if inverse_quote else [], ("BRLUSD", "BRL/USD"))
    ewz, brlusd = moves["EWZ"]["change"], moves["BRLUSD"]["change"]
    if ewz is not None and brlusd is not None:
        brazil_read = "EWZ e BRL/USD alinhados" if (ewz > 0 and brlusd > 0) or (ewz < 0 and brlusd < 0) else "EWZ e BRL/USD divergem"
    else:
        brazil_read = "cesta Brasil incompleta"

    next_event, next_at = find_next_summary_event(events, now)
    if next_event:
        event_name = str(next_event.get("event") or next_event.get("Evento") or next_event.get("name") or "Evento macro")
        event_currency = str(next_event.get("currency") or next_event.get("País") or next_event.get("Pais") or "")
        event_impact = str(next_event.get("impact") or next_event.get("importance") or "").upper()
        raw_time = str(next_event.get("time") or next_event.get("Hora") or "")
        time_label = raw_time[:5] if re.match(r"^\d{1,2}:\d{2}", raw_time) else "horário n/d"
        event_date_label = "Hoje" if next_at.date() == now.date() else next_at.strftime("%d/%m")
        next_label = f"{event_date_label} · {time_label} · {event_currency} · {event_impact}"
    else:
        event_name = "Sem próximo evento alto/médio na agenda carregada"
        next_label = "Janela restante da semana"

    try:
        freshness = get_source_health()
    except Exception:
        freshness = {}
    calendar_health = freshness.get("Biquote Calendar") or freshness.get("Investing Calendar") or {}
    calendar_age = calendar_health.get("age_seconds")
    if calendar_health.get("status") == "ok" and calendar_age is not None and calendar_age <= 3600:
        calendar_fresh_label = f"atualizada há {int(calendar_age // 60)} min"
    elif freshness.get("Calendario Cache"):
        calendar_fresh_label = "agenda disponível"
    elif calendar_health:
        calendar_fresh_label = "sem confirmação recente da agenda"
    else:
        calendar_fresh_label = "agenda disponível"

    live_quotes = []
    for value in moves.values():
        quote = value["quote"]
        try:
            live_age = float(quote.get("age_seconds"))
        except (TypeError, ValueError, OverflowError):
            continue
        if quote.get("is_realtime") and live_age <= 20:
            live_quotes.append(quote)
    def move_text(key):
        return moves[key]["label"]

    cards = [
        ("RISCO GLOBAL", global_read, f"S&P 500 {move_text('SPX')} · BTC {move_text('BTC')}", "neutral"),
        ("TREASURIES EUA", rates_read, f"2Y {move_text('US02Y')} · 10Y {move_text('US10Y')} · 30Y {move_text('US30Y')}", "neutral"),
        ("DÓLAR & FX", f"DXY {move_text('DXY')}", f"EUR/USD {move_text('EURUSD')} · AUD/JPY {move_text('AUDJPY')}", "neutral"),
        ("BRASIL", brazil_read, f"EWZ {move_text('EWZ')} · BRL/USD {move_text('BRLUSD')} · USDT/BRL {move_text('USDTBRL')}", "neutral"),
        ("COMMODITIES", f"Ouro {move_text('GOLD')}", f"Brent {move_text('BRENT')} · WTI {move_text('WTI')}", "neutral"),
        ("PRÓXIMO EVENTO", event_name, next_label, "event"),
    ]
    st.markdown("### Mercado em 30 segundos")
    st.markdown("""
    <style>
      .resumo-exec-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin:4px 0 6px}
      .resumo-exec-tile{min-width:0;border-top:2px solid #324255;padding:9px 10px 8px;background:#0d131b}
      .resumo-exec-tile.event{border-color:#F4C95D}
      .resumo-exec-label{font-size:.57rem;font-weight:850;color:#8fa0b3;letter-spacing:.04em}
      .resumo-exec-value{font-size:.78rem;font-weight:850;color:#eef3f8;margin-top:5px;line-height:1.25}
      .resumo-exec-detail{font-size:.62rem;color:#9aa9b9;margin-top:4px;line-height:1.35}
      @media(max-width:1100px){.resumo-exec-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
      @media(max-width:680px){.resumo-exec-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
    </style>
    """, unsafe_allow_html=True)
    cards_html = "".join(
        f"<article class='resumo-exec-tile {kind}'><div class='resumo-exec-label'>{html.escape(title)}</div>"
        f"<div class='resumo-exec-value'>{html.escape(value)}</div><div class='resumo-exec-detail'>{html.escape(detail)}</div></article>"
        for title, value, detail, kind in cards
    )
    st.markdown(f"<div class='resumo-exec-grid'>{cards_html}</div>", unsafe_allow_html=True)
    st.caption(
        f"WebSocket recente em {len(live_quotes)}/{len(moves)} fatores · agenda {calendar_fresh_label}. "
        "Variações comparadas ao fechamento anterior quando disponível; horários de sessão podem diferir."
    )
    _render_resumo_market_sessions(now)


def _render_resumo_market_sessions(now):
    from execution.global_intraday_performance import INSTRUMENTS, apply_latest_websocket_ticks
    from execution.market_sessions import calculate_session_performance, describe_session_performance, market_session_state

    state = market_session_state(now)
    active_text = " · ".join(
        f"{item['region']} ({', '.join(item['markets'])})" for item in state["active"]
    ) or "Nenhuma sessão tradicional aberta"
    next_session = state.get("next")
    if next_session:
        next_open = next_session["opens_at"]
        next_text = f"{next_session['region']} · {next_session['market']}"
        next_detail = f"Abre às {next_open:%H:%M} BRT · {next_open:%d/%m}"
    else:
        next_text, next_detail = "Sem próxima abertura identificada", ""

    st.markdown("#### Sessões globais · leitura do fluxo")
    status_cols = st.columns(2, gap="medium")
    status_cols[0].metric("Sessão agora", active_text)
    status_cols[1].metric("Próxima sessão", next_text, next_detail)

    try:
        payload = get_terminal_global_asset_performance_data() or {}
        candles = payload.get("candles")
        if candles is None or candles.empty:
            st.info("Histórico intradiário indisponível; a leitura por sessão aparecerá quando houver candles das fontes.")
            return
        tick_ages = {}
        try:
            hub = get_cryptodash_realtime_hub()
            candles, tick_ages = apply_latest_websocket_ticks(candles, hub.latest_quotes())
        except Exception:
            pass
        sessions = calculate_session_performance(candles, now)
    except Exception as exc:
        st.info(f"Leitura de sessões indisponível nesta atualização ({type(exc).__name__}).")
        return

    session_map = {item["region"]: item for item in sessions}
    story_cards = []
    for region in ("ÁSIA", "EUROPA", "NOVA YORK", "BRASIL"):
        session = session_map.get(region, {})
        status = str(session.get("status") or "sem janela")
        date_label = session.get("date")
        suffix = f" · {date_label:%d/%m}" if date_label else ""
        detail = describe_session_performance(session)
        if session.get("start") and session.get("end"):
            detail += f" Janela {session['start']:%d/%m %H:%M}–{session['end']:%d/%m %H:%M} BRT."
        story_cards.append(
            f"<article class='resumo-session-story {html.escape(region.lower().replace(' ', '-'))}'>"
            f"<div class='resumo-session-title'>{html.escape(region)}<span>{html.escape(status.upper())}{html.escape(suffix)}</span></div>"
            f"<div class='resumo-session-copy'>{html.escape(detail)}</div></article>"
        )

    columns = list(candles.columns)
    spec_map = {item["label"]: item for item in INSTRUMENTS}
    sessions_for_grid = [session_map.get(region, {}) for region in ("ÁSIA", "EUROPA", "NOVA YORK", "BRASIL")]
    header = "<div class='resumo-session-grid resumo-session-header'><div>ATIVO</div>"
    for session in sessions_for_grid:
        region = str(session.get("region") or "Sessão")
        date_label = f"{session['date']:%d/%m}" if session.get("date") else "—"
        partial = any(
            value.get("partial")
            for value in (session.get("assets") or {}).values()
            if isinstance(value, dict)
        )
        status_label = str(session.get("status") or "sem dados").upper()
        if partial:
            status_label += " · PARCIAL"
        header += (
            f"<div><b>{html.escape(region)}</b><small>{html.escape(date_label)} · {html.escape(status_label)}</small></div>"
        )
    header += "</div>"

    rows = []
    for label in columns:
        spec = spec_map.get(str(label), {})
        provider = str(spec.get("provider") or "")
        row = (
            "<div class='resumo-session-grid resumo-session-row'>"
            f"<div class='resumo-session-asset'><b>{html.escape(str(label))}</b><small>{html.escape(provider)}</small></div>"
        )
        for session in sessions_for_grid:
            result = (session.get("assets") or {}).get(str(label), {})
            change = result.get("change") if isinstance(result, dict) else None
            if change is None:
                cell = "<span class='resumo-session-empty'>—</span>"
            else:
                value = float(change)
                tone = "positive" if value > 0 else "negative" if value < 0 else "flat"
                unit = str(result.get("unit") or "%")
                cell = f"<b class='resumo-session-change {tone}'>{value:+.1f} {html.escape(unit)}</b>"
                if result.get("partial"):
                    cell += "<small class='resumo-session-partial'>trecho disponível</small>"
            row += f"<div class='resumo-session-cell'>{cell}</div>"
        rows.append(row + "</div>")

    st.markdown("""
    <style>
      .resumo-session-status{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:4px 0 10px}
      .resumo-session-stories{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:8px 0 13px}
      .resumo-session-story{min-width:0;border-left:2px solid #3b82a0;background:#101720;padding:9px 10px}
      .resumo-session-story.nova-york{border-color:#48b6d2}.resumo-session-story.europa{border-color:#f0b94a}
      .resumo-session-story.brasil{border-color:#28b88a}.resumo-session-story.ásia{border-color:#b28dff}
      .resumo-session-title{display:flex;justify-content:space-between;gap:5px;color:#e7edf4;font-size:.65rem;font-weight:850}
      .resumo-session-title span{color:#8fa0b3;font-size:.52rem;white-space:nowrap}
      .resumo-session-copy{color:#aab6c4;font-size:.61rem;line-height:1.4;margin-top:6px}
      .resumo-session-grid{display:grid;grid-template-columns:minmax(105px,1.25fr) repeat(4,minmax(95px,1fr));min-width:505px}
      .resumo-session-header>div{padding:7px 8px;background:#131c27;border-bottom:1px solid #344253;color:#dbe5ef;font-size:.61rem}
      .resumo-session-header small,.resumo-session-asset small{display:block;color:#8190a2;font-size:.52rem;margin-top:3px}
      .resumo-session-row>div{padding:7px 8px;border-bottom:1px solid #202b38;min-width:0}
      .resumo-session-asset b{color:#e7edf4;font-size:.64rem}.resumo-session-cell{text-align:center}
      .resumo-session-change{font-size:.63rem;font-variant-numeric:tabular-nums}
      .resumo-session-change.positive{color:#29c58b}.resumo-session-change.negative{color:#f06470}.resumo-session-change.flat{color:#9aa9b9}
      .resumo-session-empty{color:#596778;font-size:.66rem}
      .resumo-session-partial{display:block;color:#f0bd58;font-size:.49rem;margin-top:2px}
      .resumo-session-matrix{overflow-x:auto}
      @media(max-width:850px){.resumo-session-stories{grid-template-columns:repeat(2,minmax(0,1fr))}}
      @media(max-width:520px){.resumo-session-stories{grid-template-columns:1fr}.resumo-session-status{grid-template-columns:1fr}}
    </style>
    """, unsafe_allow_html=True)
    st.markdown(f"<div class='resumo-session-stories'>{''.join(story_cards)}</div>", unsafe_allow_html=True)
    st.markdown(f"<div class='resumo-session-matrix'>{header}{''.join(rows)}</div>", unsafe_allow_html=True)
    available_sources = sorted({
        str((payload.get("sources") or {}).get(label, {}).get("provider"))
        for label in columns
        if (payload.get("sources") or {}).get(label, {}).get("provider")
    })
    tick_label = f" · {len(tick_ages)} ativos com tick WebSocket fresco" if tick_ages else ""
    st.caption(
        f"Retorno medido entre o primeiro e o último candle de 5 min observado em cada janela · "
        f"fontes {', '.join(available_sources) or 'n/d'}{tick_label}. "
        "Treasuries em pontos-base; demais ativos em variação percentual. Traço amarelo indica cobertura parcial da sessão. "
        "A grade inclui somente ativos com candles intradiários neste feed; outras cotações do Resumo não são estimadas por sessão. "
        "Contratos perpétuos são referências sintéticas; sessões e feriados seguem horários indicativos."
    )


def _render_resumo_calendar_panel(events, today, global_data):
    from execution.macro_calendar_ai import interpret_event
    from execution.summary_calendar import (
        filter_summary_calendar_events,
        next_important_summary_calendar_events,
        split_summary_calendar_events,
        summary_calendar_country,
        summary_calendar_impact,
    )

    _, _, week_start, week_end = split_summary_calendar_events(events, today)

    def event_date(event):
        raw = str(event.get("date") or event.get("Date") or event.get("datetime") or "")[:10]
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            return None

    def impact_rank(event):
        impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
        if impact in {"high", "alto"}:
            return 0
        if impact in {"medium", "médio", "medio"}:
            return 1
        if impact in {"low", "baixo"}:
            return 2
        if impact in {"holiday", "feriado"}:
            return 3
        return 4

    valid_events = [event for event in (events or []) if isinstance(event, dict) and event_date(event)]

    def event_sort_key(event):
        return (
            impact_rank(event),
            str(event.get("time") or event.get("Hora") or "99:99"),
            str(event.get("event") or event.get("Evento") or event.get("name") or ""),
        )

    country_labels = {}
    for event in valid_events:
        key, label = summary_calendar_country(event)
        country_labels[key] = label
    country_options = sorted(country_labels, key=lambda key: country_labels[key])
    default_countries = [key for key in ("USD", "BRL") if key in country_labels]
    impact_labels = {
        "HIGH": "Alto",
        "MEDIUM": "Médio",
        "LOW": "Baixo",
        "HOLIDAY": "Feriado",
        "UNKNOWN": "Não informado",
    }
    impact_options = [key for key in impact_labels if any(summary_calendar_impact(event) == key for event in valid_events)]
    filter_country_col, filter_impact_col = st.columns([1.5, 1], gap="medium")
    with filter_country_col:
        selected_countries = st.multiselect(
            "Países / moedas",
            options=country_options,
            default=default_countries,
            format_func=lambda key: country_labels.get(key, key),
            key="resumo_calendar_countries",
            placeholder="Todos os países",
        )
    with filter_impact_col:
        selected_impacts = st.multiselect(
            "Impacto",
            options=impact_options,
            default=impact_options,
            format_func=lambda key: impact_labels[key],
            key="resumo_calendar_impacts",
            placeholder="Todos os impactos",
        )

    filtered_events = filter_summary_calendar_events(valid_events, set(selected_countries), set(selected_impacts))
    today_events = sorted((event for event in filtered_events if event_date(event) == today), key=event_sort_key)
    week_events = sorted(
        (event for event in filtered_events if week_start <= event_date(event) <= week_end),
        key=lambda event: (event_date(event), *event_sort_key(event)),
    )
    next_events = next_important_summary_calendar_events(filtered_events, today, limit=3) if not today_events else []
    source_names = sorted({str(event.get("source")) for event in (events or []) if isinstance(event, dict) and event.get("source")})
    st.markdown("#### Calendário econômico")
    st.caption(f"Hoje e semana · {week_start.strftime('%d/%m')}–{week_end.strftime('%d/%m')} · {', '.join(source_names) or 'fonte não identificada'}")
    st.caption(f"Exibindo {len(filtered_events)} de {len(valid_events)} eventos com os filtros selecionados.")
    st.markdown("""
    <div class="resumo-calendar-legend">
      <span class="high">ALTO · maior potencial de volatilidade</span>
      <span class="medium">MÉDIO · reação possível</span>
      <span class="low">BAIXO · efeito geralmente mais limitado</span>
      <span class="holiday">FERIADO / N/D</span>
    </div>
    """, unsafe_allow_html=True)

    def render_event(event, *, day_label=None, interpret=False):
        impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().upper()
        if impact in {"HIGH", "ALTO"}:
            impact_label, impact_class = "ALTO", "high"
        elif impact in {"MEDIUM", "MÉDIO", "MEDIO"}:
            impact_label, impact_class = "MÉDIO", "medium"
        elif impact in {"LOW", "BAIXO"}:
            impact_label, impact_class = "BAIXO", "low"
        elif impact in {"HOLIDAY", "FERIADO"}:
            impact_label, impact_class = "FERIADO", "holiday"
        else:
            impact_label, impact_class = "N/D", "unknown"
        event_date = str(event.get("date") or event.get("Date") or "")[:10]
        time_label = str(event.get("time") or event.get("Hora") or "Horário n/d")
        currency = str(event.get("currency") or event.get("País") or event.get("Pais") or event.get("country") or event.get("Country") or "—")
        label = str(event.get("event") or event.get("Evento") or event.get("name") or "Evento macro")
        def display_value(*keys):
            for key in keys:
                value = event.get(key)
                if value is not None and str(value).strip().casefold() not in {"", "---", "--", "—", "-", "none", "null", "n/a"}:
                    return str(value).strip()
            return "—"

        forecast = display_value("forecast", "projection", "Projeção", "Projecao")
        previous = display_value("previous", "Anterior")
        actual = display_value("actual", "Atual", "realizado")
        details = f"Consenso {forecast} · Anterior {previous}"
        if actual not in {"—", "---", "", "None"}:
            details = f"Atual {actual} · {details}"
        source = display_value("source", "fonte")
        source_url = str(event.get("source_url") or "").strip()
        source_html = ""
        source_parts = []
        actual_source = str(event.get("actual_source") or (source if actual not in {"—", "---"} else "")).strip()
        forecast_source = str(event.get("forecast_source") or (source if forecast != "—" else "")).strip()
        if actual_source:
            source_parts.append(f"Realizado · {actual_source}")
        if forecast_source:
            source_parts.append(f"Agenda/consenso · {forecast_source}")
        if source_parts or source_url:
            refreshed_at = str(event.get("summary_refreshed_at") or "")
            refreshed_label = ""
            if refreshed_at:
                try:
                    refreshed_dt = datetime.fromisoformat(refreshed_at.replace("Z", "+00:00"))
                    if refreshed_dt.tzinfo is None:
                        refreshed_dt = refreshed_dt.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
                    refreshed_label = f" · consultado {refreshed_dt.astimezone(ZoneInfo('America/Sao_Paulo')).strftime('%H:%M')} BRT"
                except (TypeError, ValueError):
                    pass
            source_label = " · ".join(html.escape(part) for part in source_parts)
            if source_url.lower().startswith("https://"):
                source_label += f" · <a href='{html.escape(source_url, quote=True)}' target='_blank' rel='noopener noreferrer'>fonte primária</a>"
            source_html = f"<div class='resumo-calendar-detail'>{source_label}{html.escape(refreshed_label)}</div>"
        date_prefix = f"{event_date[8:10]}/{event_date[5:7]} · " if day_label and len(event_date) >= 10 else ""
        interpretation = ""
        scenario_html = ""
        if interpret:
            try:
                reading = interpret_event(event, global_data=global_data)
                interpretation = str(reading.get("operational_summary") or "")
                asset_impacts = reading.get("asset_impacts") or {}
                risk = str(reading.get("risk_classification") or "").casefold()
                shock = str(reading.get("macro_shock") or "").casefold()

                def direction(value):
                    text = str(value or "").casefold()
                    if any(term in text for term in ("risk-on forte", "risk-on moderado", "pressão de alta", "pressao de alta", "tende a subir", "alta do dólar", "subir")):
                        return "↑ possível", "up"
                    if any(term in text for term in ("risk-off forte", "risk-off moderado", "alívio", "alivio", "queda", "tende a cair", "cair")):
                        return "↓ possível", "down"
                    return "misto / incerto", "flat"

                indices_value = asset_impacts.get("S&P 500") or asset_impacts.get("Nasdaq") or risk
                dxy_value = asset_impacts.get("DXY", "")
                rates_value = asset_impacts.get("Juros", "")
                indices = direction(indices_value)
                dxy = direction(dxy_value)
                rates = direction(rates_value)
                gold_basis = " ".join((shock, str(dxy_value), str(rates_value))).casefold()
                if any(term in gold_basis for term in ("desinflacionario", "dovish", "alívio", "alivio", "queda")):
                    gold = ("↑ possível", "up")
                elif any(term in gold_basis for term in ("inflacionário", "inflacionario", "hawkish", "subir", "pressão de alta", "pressao de alta")):
                    gold = ("↓ possível", "down")
                else:
                    gold = ("misto / incerto", "flat")
                chips = [("Índices EUA", indices), ("DXY", dxy), ("Treasuries", rates), ("Ouro", gold)]
                if asset_impacts:
                    chip_html = "".join(
                        f"<span class='resumo-scenario {tone}'><b>{html.escape(name)}</b> {html.escape(value)}</span>"
                        for name, (value, tone) in chips
                    )
                    scenario_html = (
                        "<div class='resumo-scenario-wrap'><span class='resumo-scenario-label'>CENÁRIO CONDICIONAL · NÃO É PREVISÃO</span>"
                        f"<div class='resumo-scenario-chips'>{chip_html}</div></div>"
                    )
                else:
                    scenario_html = "<div class='resumo-calendar-detail'>Direção não inferida: depende do resultado versus consenso.</div>"
            except Exception:
                interpretation = ""
        card = (
            "<div class='resumo-calendar-event'>"
            f"<div class='resumo-calendar-meta'>{html.escape(date_prefix + time_label)} · {html.escape(currency)}"
            f"<span class='resumo-impact {impact_class}'>{impact_label}</span></div>"
            f"<div class='resumo-calendar-name'>{html.escape(label)}</div>"
            f"<div class='resumo-calendar-detail'>{html.escape(details)}</div>"
            f"{source_html}"
            f"{f'<div class=\"resumo-calendar-detail\">{html.escape(interpretation)}</div>' if interpretation else ''}"
            f"{scenario_html}"
            "</div>"
        )
        st.markdown(card, unsafe_allow_html=True)

    st.markdown("""
    <style>
      .resumo-calendar-legend{display:flex;flex-wrap:wrap;gap:7px;margin:8px 0 14px}
      .resumo-calendar-legend span,.resumo-impact{border:1px solid currentColor;border-radius:3px;padding:3px 6px;font-size:.58rem;font-weight:800;letter-spacing:.02em}
      .resumo-calendar-legend .high,.resumo-impact.high{color:#ff727b;background:#ff727b14}
      .resumo-calendar-legend .medium,.resumo-impact.medium{color:#f4c95d;background:#f4c95d14}
      .resumo-calendar-legend .low,.resumo-impact.low{color:#65b8e8;background:#65b8e814}
      .resumo-calendar-legend .holiday,.resumo-impact.holiday,.resumo-impact.unknown{color:#9aa9b9;background:#9aa9b914}
      .resumo-calendar-event{padding:10px 0;border-bottom:1px solid #273241}
      .resumo-calendar-meta{font-size:.64rem;color:#8fa0b3;font-weight:750;display:flex;align-items:center;gap:8px}
      .resumo-impact{margin-left:auto}
      .resumo-calendar-name{font-size:.82rem;color:#f1f5f9;font-weight:800;margin-top:4px;line-height:1.3}
      .resumo-calendar-detail{font-size:.68rem;color:#9aa9b9;margin-top:4px;line-height:1.4}
      .resumo-scenario-wrap{margin-top:7px}
      .resumo-scenario-label{font-size:.54rem;color:#8796a8;font-weight:800}
      .resumo-scenario-chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:4px}
      .resumo-scenario{font-size:.59rem;padding:3px 6px;border-radius:3px;background:#171d25;color:#bac5d1}
      .resumo-scenario b{color:#e7edf4;margin-right:3px}
      .resumo-scenario.up{border-left:2px solid #28c58a}.resumo-scenario.down{border-left:2px solid #f05d68}.resumo-scenario.flat{border-left:2px solid #f4c95d}
    </style>
    """, unsafe_allow_html=True)
    today_label = f"Hoje · {len(today_events)}" if today_events else f"Próximos importantes · {len(next_events)}"
    today_tab, week_tab = st.tabs([today_label, f"Restante da semana · {len(week_events)}"])
    with today_tab:
        if today_events:
            for event in today_events:
                impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().upper()
                render_event(event, interpret=impact in {"HIGH", "ALTO", "MEDIUM", "MÉDIO", "MEDIO"})
        elif next_events:
            st.caption("Sem eventos para hoje com estes filtros. Próximos eventos de alto e médio impacto:")
            for event in next_events:
                impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().upper()
                render_event(event, day_label=True, interpret=impact in {"HIGH", "ALTO", "MEDIUM", "MÉDIO", "MEDIO"})
        else:
            st.caption("Sem eventos hoje ou próximos eventos importantes com estes filtros.")
    with week_tab:
        if week_events:
            for event in week_events:
                impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().upper()
                render_event(event, day_label=True, interpret=impact in {"HIGH", "ALTO", "MEDIUM", "MÉDIO", "MEDIO"})
        else:
            st.caption("Nenhum evento listado para os próximos dias da semana.")


@st.fragment(run_every=60)
def _render_resumo_calendar_panel_live(events, today, global_data):
    _render_resumo_calendar_panel(_refresh_resumo_calendar_events(events), today, global_data)


@st.fragment(run_every=60)
def _render_resumo_week_calendar_3d(events):
    from datetime import timedelta

    import plotly.graph_objects as go

    from execution.summary_calendar import merge_summary_calendar_updates
    from execution.summary_month_3d import (
        build_glass_grid_geometry,
        build_week_calendar_view,
        filter_public_calendar_events,
    )

    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    selected_date = today
    week_start = today - timedelta(days=today.weekday())
    week_days = [week_start + timedelta(days=offset) for offset in range(7)]

    base_events = [event for event in (events or []) if isinstance(event, dict)]
    try:
        stored_history = fetch_app_state_cached("calendario_economico_historico") or {}
        if isinstance(stored_history, dict):
            base_events.extend(event for event in (stored_history.get("events") or []) if isinstance(event, dict))
    except Exception:
        pass
    live_events = []
    try:
        live_events = fetch_investing_calendar_live() or []
    except Exception:
        live_events = []

    all_events = filter_public_calendar_events(
        base_events + [event for event in live_events if isinstance(event, dict)]
    )
    try:
        refreshed_at = datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds")
        calendar_events = merge_summary_calendar_updates([], all_events, refreshed_at=refreshed_at)
    except Exception:
        calendar_events = all_events

    view = build_week_calendar_view(
        calendar_events,
        week_start,
        countries={"BRL", "USD"},
        impacts={"HIGH", "MEDIUM"},
        selected_date=today,
    )
    weekdays = ["SEG", "TER", "QUA", "QUI", "SEX", "SÁB", "DOM"]
    fig = go.Figure()
    grid_color = "rgba(95, 123, 143, 0.42)"
    for x in range(8):
        fig.add_trace(go.Scatter3d(
            x=[x, x], y=[0, 1], z=[0.04, 0.04], mode="lines",
            line={"color": grid_color, "width": 2}, hoverinfo="skip", showlegend=False,
        ))
    for y in range(2):
        fig.add_trace(go.Scatter3d(
            x=[0, 7], y=[y, y], z=[0.04, 0.04], mode="lines",
            line={"color": grid_color, "width": 2}, hoverinfo="skip", showlegend=False,
        ))

    tiles = view["tiles"]
    glass = build_glass_grid_geometry(tiles)
    fig.add_trace(go.Mesh3d(
        x=glass["x"], y=glass["y"], z=glass["z"],
        i=glass["i"], j=glass["j"], k=glass["k"],
        facecolor=glass["facecolor"],
        opacity=0.96,
        flatshading=True,
        lighting={"ambient": 0.32, "diffuse": 0.5, "specular": 0.95, "roughness": 0.12, "fresnel": 0.6},
        lightposition={"x": 80, "y": -100, "z": 180},
        hoverinfo="skip",
        name="Células glass",
        showlegend=False,
    ))
    fig.add_trace(go.Scatter3d(
        x=glass["edge_x"], y=glass["edge_y"], z=glass["edge_z"], mode="lines",
        line={"color": "rgba(151, 197, 214, 0.34)", "width": 1.5},
        hoverinfo="skip", showlegend=False,
    ))
    selected_tile = next((tile for tile in tiles if tile["selected"]), None)
    regular_tiles = [tile for tile in tiles if not tile["selected"]]
    fig.add_trace(go.Scatter3d(
        x=[tile["x"] for tile in regular_tiles],
        y=[tile["y"] for tile in regular_tiles],
        z=[0.1] * len(regular_tiles),
        text=[str(tile["day"]) for tile in regular_tiles],
        mode="text",
        textfont={"size": 11, "color": "#E6EDF4"},
        hoverinfo="skip",
        showlegend=False,
    ))
    if selected_tile:
        fig.add_trace(go.Scatter3d(
            x=[selected_tile["x"]],
            y=[selected_tile["y"]],
            z=[0.13],
            text=[f"{selected_tile['day']}" + (" · HOJE" if selected_date == today else "")],
            mode="text",
            textfont={"size": 12, "color": "#42E8D5"},
            hoverinfo="skip",
            showlegend=False,
        ))

    impact_style = {
        "HIGH": ("ALTO", "#FF5964", 10),
        "MEDIUM": ("MÉDIO", "#F4C95D", 8),
        "LOW": ("BAIXO", "#55C7D9", 7),
        "HOLIDAY": ("FERIADO", "#92A1B2", 7),
        "UNKNOWN": ("N/D", "#7D8996", 6),
    }
    for impact, (impact_label, color, marker_size) in impact_style.items():
        points = [point for point in view["points"] if point["impact"] == impact]
        if not points:
            continue
        stem_x, stem_y, stem_z = [], [], []
        for point in points:
            stem_x.extend([point["x"], point["x"], None])
            stem_y.extend([point["y"], point["y"], None])
            stem_z.extend([0.1, point["z"], None])
        fig.add_trace(go.Scatter3d(
            x=stem_x, y=stem_y, z=stem_z, mode="lines",
            line={"color": color, "width": 4}, hoverinfo="skip", showlegend=False,
        ))
        labels = [
            f"{point['currency']} · {point['label'][:14]}"
            if impact == "HIGH" and sum(item["day"] == point["day"] for item in view["points"]) <= 3 else ""
            for point in points
        ]
        customdata = [[
            point["date"], point["time"], point["country_label"], impact_label,
            point["label"], point["actual"], point["forecast"], point["previous"], point["source"],
        ] for point in points]
        fig.add_trace(go.Scatter3d(
            x=[point["x"] for point in points],
            y=[point["y"] for point in points],
            z=[point["z"] for point in points],
            mode="markers+text" if any(labels) else "markers",
            text=labels if any(labels) else None,
            textposition="top center",
            textfont={"size": 9, "color": color},
            marker={"size": marker_size, "color": color, "line": {"color": "#101820", "width": 1}},
            customdata=customdata,
            hovertemplate=(
                "<b>%{customdata[4]}</b><br>%{customdata[0]} · %{customdata[1]}<br>"
                "%{customdata[2]} · impacto %{customdata[3]}<br>"
                "Realizado: %{customdata[5]}<br>Consenso: %{customdata[6]}<br>"
                "Anterior: %{customdata[7]}<br>Fonte: %{customdata[8]}<extra></extra>"
            ),
            name=f"Impacto {impact_label.lower()}",
            showlegend=True,
        ))

    if selected_tile:
        fig.add_trace(go.Scatter3d(
            x=glass["selected_x"],
            y=glass["selected_y"],
            z=glass["selected_z"],
            mode="lines",
            line={"color": "#42E8D5", "width": 5},
            hoverinfo="skip",
            name="Dia selecionado",
            showlegend=False,
        ))

    fig.update_layout(
        height=520,
        margin={"l": 0, "r": 0, "t": 12, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(12,18,25,0.94)",
        font={"color": "#DCE5EC", "family": "sans-serif"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.01, "x": 0.0},
        scene={
            "bgcolor": "rgba(12,18,25,0.94)",
            "aspectmode": "manual",
            "aspectratio": {"x": 2.25, "y": 0.58, "z": 0.72},
            "camera": {"eye": {"x": 1.55, "y": -1.75, "z": 1.12}, "up": {"x": 0, "y": 0, "z": 1}},
            "xaxis": {"range": [0, 7], "tickvals": [i + 0.5 for i in range(7)], "ticktext": [f"{weekdays[i]} {week_days[i]:%d/%m}" for i in range(7)], "title": "", "showbackground": True, "backgroundcolor": "#10171F", "gridcolor": "#293746", "zeroline": False},
            "yaxis": {"range": [0, 1], "visible": False, "showbackground": True, "backgroundcolor": "#10171F", "gridcolor": "#293746", "zeroline": False},
            "zaxis": {"range": [0, 3], "tickvals": [0.1, 1.05, 1.8, 2.55], "ticktext": ["Base", "Baixo", "Médio", "Alto"], "title": "", "showbackground": True, "backgroundcolor": "#10171F", "gridcolor": "#293746", "zeroline": False},
        },
        uirevision=f"resumo-economic-week-{week_start.isoformat()}",
    )
    st.plotly_chart(
        fig,
        use_container_width=True,
        config={"displaylogo": False, "displayModeBar": True, "scrollZoom": True, "responsive": True},
        key=f"resumo_week_economic_3d_{week_start.isoformat()}",
    )
    st.markdown(f"#### Eventos de {selected_date:%d/%m/%Y}" + (" · hoje" if selected_date == today else ""))
    selected_events = [point for point in view["points"] if point["date"] == selected_date.isoformat()]
    if selected_events:
        for point in selected_events:
            impact_label = impact_style.get(point["impact"], ("N/D", "#7D8996", 6))[0]
            st.markdown(
                f"**{point['time']} · {point['country_label']} · {impact_label}**  \n"
                f"{point['label']}  \n"
                f"Realizado: {point['actual']} · Consenso: {point['forecast']} · Anterior: {point['previous']}"
            )
    else:
        st.caption("Nenhum evento visível para esta data e estes filtros na cobertura disponível.")
    if view["event_count"]:
        st.caption(
            f"{view['event_count']} evento(s) visível(is) em {view['event_days']} dia(s) · "
            f"alto {view['impact_counts'].get('HIGH', 0)} · médio {view['impact_counts'].get('MEDIUM', 0)} · "
            "marcadores mais altos indicam maior impacto informado pela fonte."
        )
    else:
        st.info("Nenhum evento BRL/USD de impacto alto ou médio consta na cobertura disponível desta semana.")


@st.fragment(run_every=30)
def render_resumo_market_rotation_radar():
    import plotly.graph_objects as go

    from execution.market_rotation_radar import (
        CANDLE_HISTORY_SYMBOLS,
        RADAR_ASSETS,
        append_live_samples,
        calculate_radar,
        market_regime,
        merge_historical_samples,
        resolve_live_quotes,
    )
    from execution.cryptodash import BINGX_FX_INSTRUMENTS
    from execution.summary_crypto_quotes import resolve_summary_crypto_quotes, summary_crypto_subscriptions

    hub = get_cryptodash_realtime_hub()
    hub.configure_group("resumo_rotation_fx", {
        "BingX": [{
            "asset": "AUDJPY",
            "instrument": BINGX_FX_INSTRUMENTS["AUDJPY"],
            "market_type": "Perpétuo",
        }],
    })
    hub.configure_group("resumo_crypto", summary_crypto_subscriptions())
    global_data = get_global_markets_data() or {}
    latest = hub.latest_quotes()
    crypto = resolve_summary_crypto_quotes(latest)

    audjpy = latest.get(("BingX", "AUDJPY", "Perpétuo")) or {}
    try:
        audjpy_age = max(0, time.time() - float(audjpy["received_at"]))
        if audjpy_age <= 20 and float(audjpy.get("price") or 0) > 0:
            crypto["__AUDJPY__"] = {
                **audjpy,
                "price": float(audjpy["price"]),
                "age_seconds": audjpy_age,
                "is_realtime": True,
                "source": "BingX WebSocket",
            }
    except (KeyError, TypeError, ValueError, OverflowError):
        pass

    live_quotes = resolve_live_quotes(global_data, crypto)
    candle_samples = {}
    try:
        candles_payload = get_terminal_global_asset_performance_data() or {}
        candles = candles_payload.get("candles")
        if candles is not None and not candles.empty:
            for label, symbol in CANDLE_HISTORY_SYMBOLS.items():
                if label not in candles.columns:
                    continue
                series = pd.to_numeric(candles[label], errors="coerce").dropna()
                rows = []
                for stamp, price in series.items():
                    stamp = pd.Timestamp(stamp)
                    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
                    rows.append((stamp.timestamp(), float(price)))
                if rows:
                    candle_samples[symbol] = rows
    except Exception:
        candle_samples = {}

    sampled_at = time.time()
    history = merge_historical_samples(
        st.session_state.get("resumo_rotation_history", {}),
        candle_samples,
        max_points=1200,
    )
    history = append_live_samples(
        history,
        live_quotes,
        now=sampled_at,
        min_interval_seconds=30,
        max_points=1200,
    )
    st.session_state["resumo_rotation_history"] = history

    st.markdown("### Market Rotation Radar")
    st.caption("Rotação intrassessão · força e aceleração relativas à própria classe · candles de 5 min nos macroativos e WebSocket nos pontos atuais")
    control_col, coverage_col = st.columns([0.42, 0.58], vertical_alignment="bottom")
    with control_col:
        window_minutes = st.selectbox(
            "Janela de força",
            options=(15, 30, 60),
            format_func=lambda value: f"{value} min",
            index=0,
            key="resumo_rotation_window",
        )
    radar = calculate_radar(history, now=sampled_at, window_minutes=window_minutes)
    classes = ["Todas"] + list(dict.fromkeys(spec["group"] for spec in RADAR_ASSETS))
    with coverage_col:
        selected_class = st.selectbox("Classe", classes, key="resumo_rotation_class")

    history_ready = len(radar)
    valid_live = len(live_quotes)
    warmup = min(
        (max(0, int((sampled_at - points[0]["ts"]) // 60)) for points in history.values() if points),
        default=0,
    )
    candle_count = len(candle_samples)
    st.caption(
        f"{history_ready}/{len(RADAR_ASSETS)} ativos válidos na janela · {valid_live} ticks WebSocket frescos · "
        f"histórico de candles disponível para {candle_count} macroativos"
    )

    filtered = [point for point in radar if selected_class == "Todas" or point["group"] == selected_class]
    if not filtered:
        st.info(f"Histórico insuficiente para esta janela. A sessão acumula {warmup} min; selecione uma janela menor ou aguarde novas amostras.")
        st.caption(
            "Ações B3 com apenas fechamento diário e cotações sem WebSocket fresco ficam fora do cálculo; "
            "isso evita interpretar dados parados como ausência de movimento."
        )
        return

    class_colors = {
        "Índices": "#4cc9f0",
        "Ações EUA": "#f4a261",
        "Treasuries": "#2dd4bf",
        "Moedas": "#a78bfa",
        "Commodities": "#f6c453",
        "Cripto": "#f472b6",
    }
    left, right = st.columns([1.55, 0.85], gap="medium")
    with left:
        fig = go.Figure()
        labels_to_show = set()
        if len(filtered) <= 14:
            labels_to_show = {point["symbol"] for point in filtered}
        else:
            by_group = {}
            for point in filtered:
                by_group.setdefault(point["group"], []).append(point)
            for rows in by_group.values():
                active = [row for row in rows if row["quadrant"] != "Neutro / sem confirmação"]
                if active:
                    labels_to_show.update((
                        max(active, key=lambda row: row["strength_score"])["symbol"],
                        min(active, key=lambda row: row["strength_score"])["symbol"],
                        max(active, key=lambda row: row["acceleration_score"])["symbol"],
                    ))
        for group in dict.fromkeys(point["group"] for point in filtered):
            rows = [point for point in filtered if point["group"] == group]
            custom = [
                [
                    point["label"], point["group"],
                    f"{point['strength_raw']:+.2f} {point['unit']}",
                    f"{point['acceleration_raw']:+.2f} {point['unit']}",
                    point["quadrant"], str(point.get("source") or "WebSocket"),
                    f"{float(point.get('age_seconds') or 0):.0f}s", str(point.get("market_type") or "referência de mercado"),
                ]
                for point in rows
            ]
            fig.add_trace(go.Scatter(
                x=[point["strength_score"] for point in rows],
                y=[point["acceleration_score"] for point in rows],
                mode="markers+text" if labels_to_show else "markers",
                name=group,
                text=[point["label"] if point["symbol"] in labels_to_show else "" for point in rows],
                textposition="top center",
                textfont={"size": 10, "color": class_colors[group]},
                marker={"size": 10, "color": class_colors[group], "line": {"width": 1, "color": "#0b1118"}},
                customdata=custom,
                hovertemplate=(
                    "<b>%{customdata[0]}</b> · %{customdata[1]}<br>"
                    "Força relativa: %{customdata[2]}<br>Aceleração relativa: %{customdata[3]}<br>"
                    "%{customdata[4]}<br>Fonte: %{customdata[5]} · idade %{customdata[6]}<br>"
                    "Instrumento: %{customdata[7]}<extra></extra>"
                ),
            ))
        quadrant_labels = [
            (2.35, 2.95, "LÍDERES · ACELERANDO"), (-2.35, 2.95, "FRACOS · RECUPERANDO"),
            (-2.35, -2.95, "PRESSÃO · DESACELERANDO"), (2.35, -2.95, "LÍDERES · PERDENDO RITMO"),
            (0, 0, "NEUTRO"),
        ]
        for x, y, label in quadrant_labels:
            fig.add_annotation(
                x=x, y=y, text=label, showarrow=False,
                font={"size": 8, "color": "#718096"},
                bgcolor="rgba(8,13,19,.72)", borderpad=2,
            )
        shapes = [
            {"type": "rect", "xref": "x", "yref": "y", "x0": 0, "x1": 3.3, "y0": 0, "y1": 3.3, "fillcolor": "rgba(20,184,140,.055)", "line": {"width": 0}, "layer": "below"},
            {"type": "rect", "xref": "x", "yref": "y", "x0": -3.3, "x1": 0, "y0": 0, "y1": 3.3, "fillcolor": "rgba(76,201,240,.045)", "line": {"width": 0}, "layer": "below"},
            {"type": "rect", "xref": "x", "yref": "y", "x0": -3.3, "x1": 0, "y0": -3.3, "y1": 0, "fillcolor": "rgba(240,93,104,.05)", "line": {"width": 0}, "layer": "below"},
            {"type": "rect", "xref": "x", "yref": "y", "x0": 0, "x1": 3.3, "y0": -3.3, "y1": 0, "fillcolor": "rgba(244,162,97,.045)", "line": {"width": 0}, "layer": "below"},
        ]
        shapes.extend({"type": "circle", "xref": "x", "yref": "y", "x0": -radius, "x1": radius, "y0": -radius, "y1": radius, "line": {"color": "rgba(148,163,184,.18)", "width": 1, "dash": "dot"}, "layer": "below"} for radius in (1, 2, 3))
        fig.update_layout(
            template="plotly_dark", height=540,
            margin={"l": 42, "r": 18, "t": 24, "b": 46},
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0c1219",
            legend={"orientation": "h", "y": 1.1, "x": 0, "font": {"size": 10}},
            hoverlabel={"bgcolor": "#101923", "font_size": 12},
            shapes=shapes,
        )
        fig.add_hline(y=0, line={"color": "#9aa8b8", "width": 1, "dash": "dash"})
        fig.add_vline(x=0, line={"color": "#9aa8b8", "width": 1, "dash": "dash"})
        fig.update_xaxes(range=[-3.3, 3.3], title="Força relativa à classe · fraca ← → forte", zeroline=False, gridcolor="#202c38")
        fig.update_yaxes(range=[-3.3, 3.3], title="Aceleração relativa · desacelerando ← → acelerando", zeroline=False, gridcolor="#202c38", scaleanchor="x", scaleratio=1)
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False}, key="resumo_market_rotation_chart")
        st.caption("Zona central é neutra (±0,35 desvios). Escores robustos calculados dentro da classe; yields são medidos em bps antes da normalização.")

    with right:
        st.markdown("#### Leitura da rotação")
        st.markdown(f"**{html.escape(market_regime(filtered))}**")
        quadrant_order = (
            "Forte e acelerando", "Forte, perdendo impulso",
            "Fraco, melhorando", "Fraco e desacelerando", "Neutro / sem confirmação",
        )
        for quadrant in quadrant_order:
            rows = sorted(
                (point for point in filtered if point["quadrant"] == quadrant),
                key=lambda point: (point["strength_score"], point["acceleration_score"]),
                reverse=quadrant in {"Forte e acelerando", "Forte, perdendo impulso"},
            )[:4]
            if rows:
                names = " · ".join(f"{row['label']} ({row['group']})" for row in rows)
                st.markdown(f"**{quadrant}**  \n{html.escape(names)}")
        group_points = {}
        for point in filtered:
            group_points.setdefault(point["group"], []).append(point)
        group_spreads = {
            group: max(row["strength_score"] for row in rows) - min(row["strength_score"] for row in rows)
            for group, rows in group_points.items() if len(rows) >= 2
        }
        if group_spreads:
            widest = max(group_spreads, key=group_spreads.get)
            leader = max(group_points[widest], key=lambda row: row["strength_score"])
            laggard = min(group_points[widest], key=lambda row: row["strength_score"])
            st.markdown(
                f"**Maior dispersão intraclasse**  \n{html.escape(widest)}: "
                f"{html.escape(leader['label'])} à frente de {html.escape(laggard['label'])}."
            )
        st.caption("Radar descritivo de rotação, não sinal de compra/venda. Instrumentos sintéticos e sessões diferentes limitam comparações.")

    with st.expander("Cobertura e método", expanded=False):
        missing = [spec["label"] for spec in RADAR_ASSETS if spec["symbol"] not in live_quotes]
        st.write(f"Janela de força: {window_minutes} min. Aceleração: retorno dos últimos 5 min menos o bloco de 5 min anterior.")
        st.write(f"São usados somente ticks WebSocket frescos (até 90 s). Amostras na sessão atual: {len(live_quotes)} ativos no último ciclo.")
        st.write("Eixos centralizados e normalizados por classe; a faixa neutra evita classificar ruído como liderança ou pressão.")
        if missing:
            st.write("Sem WebSocket fresco neste ciclo: " + ", ".join(missing) + ".")
        st.write("Ações B3 com apenas fechamento diário não entram no radar intradiário até haver candles ao vivo comparáveis.")


def pagina_resumo():
    """Fast market-entry page assembled from existing dashboard data engines."""
    from execution.summary_calendar import split_summary_calendar_events

    st.title("Resumo")
    st.caption("Visão consolidada do mercado · fontes, horário e natureza dos dados identificados")
    if st.button("↻ Atualizar resumo", key="resumo_refresh", help="Atualiza o Resumo e consulta o calendário econômico ao vivo"):
        st.session_state["resumo_force_calendar_refresh"] = True
        fetch_app_state_cached.clear()
        get_macro_news_hub_cached.clear()
        load_bloomberg_news_feed.clear()
        fetch_investing_calendar_live.clear()
        _fetch_resumo_b3_quotes.clear()
        st.rerun()

    global_data = get_global_markets_data() or {}
    categories = global_data.get("categories", global_data) if isinstance(global_data, dict) else {}
    all_quotes = [row for rows in categories.values() if isinstance(rows, list) for row in rows if isinstance(row, dict)]
    by_symbol = {}
    for row in all_quotes:
        for key in (row.get("symbol"), row.get("ticker"), row.get("name"), row.get("display_symbol"), row.get("underlying")):
            if key:
                by_symbol[str(key).upper()] = row

    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    events = get_calendar_data() or []
    if isinstance(events, dict):
        events = events.get("events") or events.get("value") or []
    _, calendar_week, _, _ = split_summary_calendar_events(events, today)
    force_calendar_refresh = bool(st.session_state.pop("resumo_force_calendar_refresh", False))
    if force_calendar_refresh or not calendar_week:
        if force_calendar_refresh:
            with st.spinner("Consultando o calendário econômico e os dados realizados..."):
                live_events = fetch_investing_calendar_live() or []
        else:
            live_events = fetch_investing_calendar_live() or []
        if live_events:
            from execution.summary_calendar import merge_summary_calendar_updates

            refreshed_at = datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds")
            events = merge_summary_calendar_updates(events, live_events, refreshed_at=refreshed_at)
            st.session_state["resumo_calendar_last_refresh"] = refreshed_at
        elif force_calendar_refresh:
            st.warning("O feed ao vivo do calendário não respondeu nesta atualização; os últimos dados disponíveis foram mantidos.")

    render_resumo_daily_analysis(events, today)
    calendar_col, yield_curve_col = st.columns([1.15, 0.85], gap="medium")
    with calendar_col:
        _render_resumo_calendar_panel_live(events, today, global_data)
    with yield_curve_col:
        st.markdown("#### Curva de juros americana")
        render_yield_curve_regime_panel()
        render_koyfin_terminal_trading_embed()

    _render_resumo_executive_summary(
        global_data,
        all_quotes,
        events,
        datetime.now(ZoneInfo("America/Sao_Paulo")),
    )

    secao_fluxo_estrangeiro_fragment()

    st.markdown("### Notícias")
    mural_col, feed_col = st.columns([1, 1], gap="medium")
    with mural_col:
        try:
            render_macro_news_hub(show_briefing=False, max_items=10, height=760)
        except Exception as exc:
            st.warning(f"Mural macro indisponível: {type(exc).__name__}")
    with feed_col:
        render_terminal_global_news_styles()
        render_bloomberg_news_feed_fragment(compact=True)
    try:
        br_rows = _fetch_resumo_b3_quotes()
    except Exception as exc:
        br_rows = []
        st.warning(f"Cesta B3 indisponível nesta atualização: {type(exc).__name__}")

    render_resumo_quote_boards(br_rows)
    render_resumo_crypto_panel()

    st.markdown("#### Intraday performance")
    render_terminal_global_asset_performance_chart()
    st.caption("Comparativo existente desde 00:00 BRT, candles públicos de 5 min com overlay de ticks WebSocket frescos. Índices, commodities e yields perpétuos são referências sintéticas; não equivalem ao mercado à vista nem a taxas oficiais.")


@st.cache_data(ttl=21600, show_spinner=False)
def _fetch_terminal_b3_profit_price_cached(symbol: str, ticker: str, period: str, has_brapi_key: bool):
    from execution.terminal_b3 import download_profit_vs_price

    api_key = _get_secret_value("BRAPI_API_KEY", "BRAPI_TOKEN")
    return download_profit_vs_price(
        symbol,
        ticker,
        period,
        api_key=api_key if has_brapi_key else "",
    )


@st.cache_data(ttl=900, show_spinner=False)
def _fetch_gamma_cached(underlying: str, cache_schema: str = "gamma-chain-v3"):
    from execution.gamma_zones import fetch_options

    api_key = _get_secret_value("BRAPI_API_KEY", "BRAPI_TOKEN") if underlying == "EWZ" else ""
    return fetch_options(underlying, api_key)


@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_gamma_daily_history_cached(underlying: str):
    from execution.gamma_zones import fetch_underlying_daily_history

    return fetch_underlying_daily_history(underlying, period="1y")


@st.cache_data(ttl=90, show_spinner=False)
def _fetch_gamma_intraday_cached(underlying: str):
    from execution.gamma_zones import fetch_underlying_intraday_bars

    return fetch_underlying_intraday_bars(underlying, interval="5m", period="5d")


def _get_dashboard_underlying_snapshot(underlying: str):
    payload = get_global_markets_data() or fetch_app_state_cached("mercados_globais") or {}
    categories = payload.get("categories", {}) if isinstance(payload, dict) else {}
    for items in categories.values():
        if not isinstance(items, list):
            continue
        for item in items:
            if str(item.get("symbol", "")).upper() == underlying or str(item.get("ticker", "")).upper() == underlying:
                return {
                    "price": item.get("price"),
                    "previous_close": item.get("prev_close") or item.get("previous_close"),
                    "source": item.get("source") or "motor de cotações",
                    "timestamp": item.get("source_timestamp") or item.get("updated_at"),
                    "age_seconds": item.get("age_seconds"),
                    "is_realtime": bool(item.get("is_realtime")),
                    "change": item.get("change"),
                    "change_basis": item.get("change_basis"),
                    "market_type": item.get("market_type"),
                    "mapping_note": item.get("mapping_note"),
                }
    return {}


@st.fragment(run_every=5)
def render_gamma_live_reference(underlying: str):
    quote = _get_dashboard_underlying_snapshot(underlying)
    price = quote.get("price")
    if price is None:
        st.info(f"{underlying}: aguardando cotação compartilhada; zonas GEX e cadeia não são atualizadas por este bloco.")
        return
    try:
        formatted_price = f"${float(price):,.2f}"
    except (TypeError, ValueError, OverflowError):
        formatted_price = "—"
    age = quote.get("age_seconds")
    try:
        age_seconds = max(0, int(float(age))) if age is not None else None
    except (TypeError, ValueError, OverflowError):
        age_seconds = None
    is_live = quote.get("is_realtime") and age_seconds is not None and age_seconds <= 20
    change = quote.get("change")
    try:
        delta = f"{float(change):+.2f}%" if change is not None else None
    except (TypeError, ValueError, OverflowError):
        delta = None
    status = f"{quote.get('source', 'Fonte não identificada')} · {age_seconds}s" if is_live else f"Referência não WS fresca · {quote.get('source', 'fonte de fallback')}"
    st.metric(f"{underlying} · referência { 'ao vivo' if is_live else 'mais recente' }", formatted_price, delta)
    st.caption(f"{status} · {quote.get('market_type') or 'mercado não identificado'} · {quote.get('timestamp') or 'horário não informado'}")
    st.caption("O tick atualiza esta referência. Candles, cadeia/opções e níveis GEX permanecem no último cálculo manual; derivativos podem ser proxies sintéticas.")


def _gamma_history_key(underlying: str) -> str:
    return "ewz_gamma_history" if underlying == "EWZ" else f"{underlying.lower()}_gamma_history"


def _load_gamma_history(underlying: str):
    history_key = _gamma_history_key(underlying)
    history = fetch_app_state(history_key) or []
    if isinstance(history, list) and history:
        return history, "Supabase compartilhado"
    path = os.path.join(LOCAL_TMP_DIR, f"{underlying.lower()}_gamma_history.json")
    try:
        with open(path, "r", encoding="utf-8") as history_file:
            value = json.load(history_file)
        return (value if isinstance(value, list) else []), "cache local"
    except (OSError, json.JSONDecodeError):
        return [], ""


def _save_gamma_history(underlying: str, history):
    saved, warning = sync_app_state_value(_gamma_history_key(underlying), history)
    if saved:
        return "Supabase compartilhado", ""
    try:
        os.makedirs(LOCAL_TMP_DIR, exist_ok=True)
        path = os.path.join(LOCAL_TMP_DIR, f"{underlying.lower()}_gamma_history.json")
        with open(path, "w", encoding="utf-8") as history_file:
            json.dump(history, history_file, ensure_ascii=False, indent=2)
        return "cache local", warning
    except OSError as exc:
        return "não salvo", f"{warning} {exc}".strip()


def pagina_gama():
    """Options gamma maps for supported ETFs, clearly labeled as estimates."""
    import numpy as np
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    from execution.gamma_zones import SUPPORTED_UNDERLYINGS

    underlying = st.selectbox("Ativo", sorted(SUPPORTED_UNDERLYINGS), key="gamma_underlying_selector", format_func=lambda symbol: f"{symbol} · {'Brasil' if symbol == 'EWZ' else 'Nasdaq 100'}")
    state_fields = ("data", "error", "price_history", "quote", "history_error", "intraday_error", "intraday", "history", "history_store", "history_warning")
    asset_states = st.session_state.setdefault("gamma_asset_states", {})
    active_underlying = st.session_state.get("gamma_active_underlying")
    if active_underlying:
        asset_states[active_underlying] = {
            field: st.session_state[f"ewz_gamma_{field}"]
            for field in state_fields
            if f"ewz_gamma_{field}" in st.session_state
        }
    if active_underlying != underlying:
        saved_state = asset_states.get(underlying, {})
        for field in state_fields:
            key = f"ewz_gamma_{field}"
            if field in saved_state:
                st.session_state[key] = saved_state[field]
            else:
                st.session_state.pop(key, None)
    st.session_state["gamma_active_underlying"] = underlying

    def persist_asset_state():
        asset_states[underlying] = {
            field: st.session_state[f"ewz_gamma_{field}"]
            for field in state_fields
            if f"ewz_gamma_{field}" in st.session_state
        }

    st.title("Gama")
    st.caption(f"{underlying} · zonas de exposição à gama estimada por strike e vencimento")
    render_gamma_live_reference(underlying)
    st.warning(
        "GEX é uma estimativa: calls positivas e puts negativas são uma convenção, não posições observadas de dealers. "
        "As cotações Yahoo podem ter atraso e o open interest pode refletir a sessão anterior; a gamma é estimada localmente. "
        "Não é fluxo intradiário nem recomendação de operação."
    )
    col_button, col_source = st.columns([1, 3])
    with col_button:
        load = st.button("Atualizar GEX + intraday", type="primary", use_container_width=True, key=f"{underlying.lower()}_gamma_load")
    with col_source:
        st.caption(f"Ativo: {underlying} · Yahoo Finance sem chave{ ' · Brapi Pro como fallback opcional' if underlying == 'EWZ' else ''}.")
    if load:
        _fetch_gamma_cached.clear()
        _fetch_gamma_daily_history_cached.clear()
        _fetch_gamma_intraday_cached.clear()
        get_ewz_vwap_plotly_data.clear()
        st.session_state.pop("ewz_gamma_data", None)
        st.session_state.pop("ewz_gamma_error", None)
        st.session_state.pop("ewz_gamma_price_history", None)
        st.session_state.pop("ewz_gamma_quote", None)
        st.session_state.pop("ewz_gamma_history_error", None)
        st.session_state.pop("ewz_gamma_intraday_error", None)
        with st.spinner(f"Consultando vencimentos e gregas do {underlying}..."):
            try:
                result = _fetch_gamma_cached(underlying, "gamma-chain-v3")
                st.session_state["ewz_gamma_data"] = result
                from execution.gamma_history import make_gamma_snapshot, merge_gamma_snapshots

                history, _ = _load_gamma_history(underlying)
                observed_at = datetime.now(timezone.utc).isoformat()
                snapshot = make_gamma_snapshot(result, observed_at)
                history = merge_gamma_snapshots(history, snapshot)
                history_store, history_warning = _save_gamma_history(underlying, history)
                st.session_state["ewz_gamma_history"] = history
                st.session_state["ewz_gamma_history_store"] = history_store
                st.session_state["ewz_gamma_history_warning"] = history_warning
            except Exception as exc:
                st.session_state["ewz_gamma_error"] = str(exc)
            try:
                st.session_state["ewz_gamma_price_history"] = _fetch_gamma_daily_history_cached(underlying)
                st.session_state["ewz_gamma_quote"] = _get_dashboard_underlying_snapshot(underlying)
            except Exception as exc:
                st.session_state["ewz_gamma_history_error"] = str(exc)
            try:
                st.session_state["ewz_gamma_intraday"] = _fetch_gamma_intraday_cached(underlying)
            except Exception as yahoo_exc:
                yahoo_detail = str(yahoo_exc).strip().replace("\n", " ")[:180] or type(yahoo_exc).__name__
                try:
                    if underlying != "EWZ":
                        raise ValueError("O fallback de candles do motor existe apenas para EWZ.")
                    fallback = get_ewz_vwap_plotly_data()
                    fallback_source = get_source_health().get("EWZ VWAP Plotly", {}).get("source", "")
                    needed = {"open", "high", "low", "close", "volume"}
                    if fallback is None or fallback.empty or not needed.issubset(fallback.columns) or fallback_source.lower() == "dashboard snapshot":
                        raise ValueError("motor não forneceu candles OHLC reais")
                    st.session_state["ewz_gamma_intraday"] = {
                        "bars": fallback,
                        "source": f"Motor dashboard · {fallback_source or 'fonte alternativa'}",
                        "interval": "5 min",
                        "last_bar_at": fallback.index[-1].isoformat(),
                        "last_price": float(fallback["close"].iloc[-1]),
                        "source_note": f"Yahoo indisponível ({yahoo_detail}); usando fallback do motor.",
                    }
                except Exception as fallback_exc:
                    st.session_state["ewz_gamma_intraday_error"] = (
                        f"Yahoo: {yahoo_detail}; fallback do motor: {fallback_exc}"
                    )
        persist_asset_state()
    if st.session_state.get("ewz_gamma_error"):
        st.error(f"Não foi possível calcular o GEX do {underlying}: {st.session_state['ewz_gamma_error']}")
    result = st.session_state.get("ewz_gamma_data")
    if not result:
        if not st.session_state.get("ewz_gamma_error"):
            st.info(f"Clique em **Atualizar GEX + intraday** para buscar os dados do {underlying}.")
        intraday_bundle = st.session_state.get("ewz_gamma_intraday") or {}
        intraday = intraday_bundle.get("bars")
        if intraday is None or intraday.empty:
            if st.session_state.get("ewz_gamma_intraday_error"):
                st.warning(f"Gráfico intraday indisponível: {st.session_state['ewz_gamma_intraday_error']}")
        else:
            bars = intraday.copy()
            chart_index = pd.DatetimeIndex(pd.to_datetime(bars.index))
            chart_index = chart_index.tz_localize("America/Sao_Paulo") if chart_index.tz is None else chart_index
            bars.index = chart_index.tz_convert("America/New_York")
            bars = bars.dropna(subset=["close"])
            if not bars.empty:
                fallback_fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.035, row_heights=[0.78, 0.22])
                line_x, line_y, previous_stamp = [], [], None
                for stamp, value in zip(bars.index, bars["close"]):
                    if previous_stamp is not None and stamp - previous_stamp > pd.Timedelta(minutes=10):
                        line_x.append(None)
                        line_y.append(None)
                    line_x.append(stamp)
                    line_y.append(float(value))
                    previous_stamp = stamp
                fallback_fig.add_trace(go.Scatter(
                    x=line_x, y=line_y, mode="lines", name=f"{underlying} · histórico 5 min",
                    line=dict(color="#70D7CE", width=2.5), connectgaps=False,
                ), row=1, col=1)
                if "vwap_d" in bars:
                    fallback_fig.add_trace(go.Scatter(x=bars.index, y=bars["vwap_d"], mode="lines", name="VWAP sessão regular", line=dict(color="#63B3ED", width=1.5)), row=1, col=1)
                if "session" in bars:
                    for session_label, marker_color in (("Pré-mercado", "#F5A742"), ("Pós-mercado", "#A879FF"), ("Overnight (barra fornecida pela fonte)", "#43C6D8")):
                        session_bars = bars[bars["session"] == session_label]
                        if not session_bars.empty:
                            fallback_fig.add_trace(go.Scatter(
                                x=session_bars.index, y=session_bars["close"], mode="markers", name=session_label,
                                marker=dict(color=marker_color, size=5),
                                hovertemplate=f"{session_label}<br>%{{x|%d/%m %H:%M %Z}}<br>{underlying}: $%{{y:.2f}}<extra></extra>",
                            ), row=1, col=1)
                volume_colors = ["#21C997" if row.close >= row.open else "#FF5A67" for row in bars.itertuples()]
                fallback_fig.add_trace(go.Bar(x=bars.index, y=bars["volume"], name="Volume", marker_color=volume_colors, opacity=0.65), row=2, col=1)
                fallback_fig.update_layout(
                    template="plotly_dark", title=f"{underlying} · histórico intraday e horário estendido (sem zonas GEX)",
                    height=650, margin=dict(l=20, r=20, t=58, b=20), hovermode="x unified",
                    legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
                )
                fallback_fig.update_xaxes(rangeslider_visible=False, row=1, col=1)
                fallback_fig.update_xaxes(rangeslider_visible=True, row=2, col=1)
                st.plotly_chart(fallback_fig, use_container_width=True, config={"displayModeBar": True, "scrollZoom": True})
                st.caption(f"Fonte: {intraday_bundle.get('source', 'Yahoo Finance')} · série disponível de {bars.index[0].strftime('%d/%m %H:%M %Z')} a {bars.index[-1].strftime('%d/%m %H:%M %Z')}. Horário estendido e overnight dependem das barras fornecidas pela fonte; zonas GEX omitidas porque a cadeia não carregou.")
        price_bundle = st.session_state.get("ewz_gamma_price_history") or {}
        price_history = price_bundle.get("history")
        if price_history is not None and not price_history.empty:
            close_fig = go.Figure(go.Scatter(
                x=price_history.index, y=price_history["Close"], mode="lines", name=f"{underlying} · fechamento diário",
                line=dict(color="#E5EAF2", width=2),
            ))
            close_fig.update_layout(template="plotly_dark", title=f"{underlying} · histórico diário (sem zonas GEX)", xaxis_title="Pregão", yaxis_title="Preço (US$)", height=430, margin=dict(l=20, r=20, t=55, b=20))
            st.plotly_chart(close_fig, use_container_width=True, config={"displayModeBar": True, "scrollZoom": True})
        persist_asset_state()
        return

    spot = float(result["spot"])
    net_gex = float(result["net_gex_usd_1pct"])
    flip = result.get("gamma_flip")
    regime = "GEX positivo · possível amortecimento de movimentos" if net_gex >= 0 else "GEX negativo · movimentos podem se ampliar"
    kpis = st.columns(5)
    kpis[0].metric(f"{underlying} · referência", f"${spot:,.2f}")
    kpis[1].metric("GEX líquido / 1%", f"${net_gex / 1e6:,.1f} mi", help=result["sign_convention"])
    kpis[2].metric("Gamma flip estimado", f"${flip:,.2f}" if flip is not None else "Sem cruzamento")
    kpis[3].metric("Call wall", f"${result['call_wall']['strike']:,.2f}" if result.get("call_wall") else "Sem dado")
    kpis[4].metric("Put wall", f"${result['put_wall']['strike']:,.2f}" if result.get("put_wall") else "Sem dado")
    st.markdown(f"**Leitura do modelo:** {regime}.")
    zero_cols = st.columns(3)
    if result["zero_dte_available"]:
        zero_cols[0].metric("GEX 0DTE / 1%", f"${result['gex_0dte_usd_1pct'] / 1e6:,.1f} mi")
        zero_cols[1].metric("Participação 0DTE", f"{result['gex_0dte_share_pct']:.1f}%")
        zero_cols[2].caption("Há vencimento na data do pregão de referência.")
    else:
        zero_cols[0].metric("GEX 0DTE", "Não disponível")
        zero_note = (
            "Há vencimento hoje, mas a cadeia não é da sessão de hoje; não usamos esse fechamento como 0DTE atual."
            if result.get("zero_dte_expiration_present")
            else f"A fonte não trouxe vencimento do {underlying} para hoje; não inferimos 0DTE a partir de vencimentos próximos."
        )
        zero_cols[1].caption(zero_note)
    st.caption(
        f"Data do snapshot: {result.get('as_of') or 'não informada'} · {result['option_count']} séries · "
        f"{result['expiration_count']} vencimentos · Fonte: {result.get('source', 'desconhecida')} · cache de 15 min. "
        f"{result.get('source_note', '')}"
    )

    from execution.gamma_history import recent_gamma_snapshots

    stored_history = st.session_state.get("ewz_gamma_history")
    history_store = st.session_state.get("ewz_gamma_history_store")
    if stored_history is None:
        stored_history, history_store = _load_gamma_history(underlying)
        st.session_state["ewz_gamma_history"] = stored_history
        st.session_state["ewz_gamma_history_store"] = history_store
    from execution.gamma_zones import normalize_option_snapshot

    options_frame, available_option_fields = normalize_option_snapshot(result.get("options"))
    if "volume" not in available_option_fields:
        st.info("Este snapshot foi calculado por uma versão anterior e não contém volume/bid/ask. Clique em **Atualizar GEX + intraday** para buscar a cadeia completa.")
    calls = options_frame[options_frame["side"] == "call"] if not options_frame.empty else options_frame
    puts = options_frame[options_frame["side"] == "put"] if not options_frame.empty else options_frame
    total_oi = float(options_frame["open_interest"].sum()) if not options_frame.empty else 0.0
    total_volume = float(options_frame["volume"].sum(min_count=1)) if not options_frame.empty else np.nan
    volume_oi_pct = total_volume / total_oi * 100 if total_oi and np.isfinite(total_volume) else np.nan
    nearest_call = float(calls["open_interest"].sum()) if not calls.empty else 0.0
    nearest_put = float(puts["open_interest"].sum()) if not puts.empty else 0.0
    oi_put_call = nearest_put / nearest_call if nearest_call else None
    distance_flip = ((float(flip) / spot) - 1) * 100 if flip else None

    with st.container(border=True):
        st.markdown(f"#### Leitura rápida · estrutura de opções {underlying}")
        read_cols = st.columns([1.05, 1, 1, 1])
        read_cols[0].markdown(f"**Regime modelado**\n\n{'GEX positivo · hedge pode amortecer oscilações' if net_gex >= 0 else 'GEX negativo · hedge pode ampliar oscilações'}")
        read_cols[1].markdown(f"**Flip estimado**\n\n{f'${float(flip):.2f} · {distance_flip:+.2f}% do spot' if flip and distance_flip is not None else 'Sem cruzamento no intervalo calculado'}")
        read_cols[2].markdown(f"**OI puts / calls**\n\n{f'{oi_put_call:.2f}x' if oi_put_call is not None else 'Sem base suficiente'} · estoque agregado, não fluxo direcional")
        read_cols[3].markdown(f"**Volume / OI**\n\n{f'{volume_oi_pct:.1f}%' if np.isfinite(volume_oi_pct) else 'Indisponível'} · atividade observada na cadeia consultada")
        if result.get("zero_dte_available"):
            st.caption(f"Há série 0DTE no snapshot. GEX 0DTE: ${result['gex_0dte_usd_1pct'] / 1e6:,.1f} mi; OI ainda pode ser do pregão anterior.")
        else:
            st.caption("Sem vencimento 0DTE confirmado pela cadeia atual do Yahoo; não inferimos o dado a partir de outro vencimento.")
    history_rows = recent_gamma_snapshots(stored_history, 5)
    history_caption = f"Histórico próprio: {len(history_rows)} de 5 pregões registrados · armazenamento {history_store or 'não identificado'}. Ele começa quando atualizamos a cadeia; não há recuperação retroativa gratuita da cadeia completa."
    st.caption(history_caption)
    if st.session_state.get("ewz_gamma_history_warning"):
        st.caption(f"Histórico: {st.session_state['ewz_gamma_history_warning']}")

    strike_data = result["by_strike"]
    profile_data = result["profile"]
    tab_overview, tab_intraday, tab_history, tab_chain, tab_scenarios, tab_price, tab_tradingview = st.tabs(["Painel GEX", "Intraday", "Histórico", "Cadeia e IV", "Cenários", "Preço e níveis", "TradingView"])

    with tab_overview:
        st.markdown("#### Perfil de exposição por strike")
        profile_fig = go.Figure()
        profile_colors = ["#22C58B" if value >= 0 else "#F05B68" for value in strike_data["gex_usd_1pct"]]
        profile_fig.add_trace(go.Bar(
            x=strike_data["strike"], y=strike_data["gex_usd_1pct"] / 1e6,
            marker_color=profile_colors, name="GEX modelado / 1%",
            customdata=np.column_stack([strike_data["call_gex"] / 1e6, strike_data["put_gex"] / 1e6, strike_data["open_interest"]]),
            hovertemplate="Strike $%{x:.2f}<br>GEX líquido: $%{y:.2f} mi<br>Calls: $%{customdata[0]:.2f} mi<br>Puts: $%{customdata[1]:.2f} mi<br>OI: %{customdata[2]:,.0f}<extra></extra>",
        ))
        profile_fig.add_hline(y=0, line_color="#8792A2", line_width=1)
        profile_fig.add_vline(x=spot, line_color="#F5C451", line_width=2, annotation_text=f"{underlying} ${spot:.2f}")
        if flip is not None:
            profile_fig.add_vline(x=flip, line_color="#B49AFF", line_dash="dash", annotation_text="Flip estimado")
        for level_key, level_name, level_color in (("call_wall", "Call wall", "#F5A742"), ("put_wall", "Put wall", "#43C6D8")):
            level = (result.get(level_key) or {}).get("strike")
            if level:
                profile_fig.add_vline(x=float(level), line_color=level_color, line_dash="dot", annotation_text=level_name)
        profile_fig.update_layout(
            template="plotly_dark", title="GEX estimado por strike · chamadas positivas / puts negativas",
            xaxis_title="Strike", yaxis_title="GEX (US$ milhões por movimento de 1%)",
            height=470, margin=dict(l=20, r=20, t=58, b=20), hovermode="x unified",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        )
        st.plotly_chart(profile_fig, use_container_width=True, config={"displayModeBar": True, "scrollZoom": True})
        st.caption("Barras positivas e negativas seguem uma convenção heurística, não posições observadas de dealers. Open interest pode estar defasado.")

        if not options_frame.empty and {"expiration", "strike", "signed_gex"}.issubset(options_frame.columns):
            heat_source = options_frame.copy()
            heat_source["gex_millions"] = heat_source["signed_gex"] / 1e6
            strike_window = heat_source[heat_source["strike"].between(spot * 0.85, spot * 1.15)]
            if not strike_window.empty:
                heat_matrix = strike_window.pivot_table(index="strike", columns="expiration", values="gex_millions", aggfunc="sum", fill_value=0).sort_index()
                strike_strength = heat_matrix.abs().sum(axis=1)
                selected_strikes = strike_strength.nlargest(30).index
                heat_matrix = heat_matrix.loc[heat_matrix.index.intersection(selected_strikes)].sort_index()
                heat_matrix = heat_matrix.reindex(sorted(heat_matrix.columns), axis=1)
                if not heat_matrix.empty:
                    color_limit = max(float(np.nanmax(np.abs(heat_matrix.to_numpy()))), 0.01)
                    heat_fig = go.Figure(go.Heatmap(
                        z=heat_matrix.to_numpy(), x=heat_matrix.columns.tolist(), y=heat_matrix.index.tolist(),
                        zmin=-color_limit, zmax=color_limit, zmid=0,
                        colorscale=[[0, "#D94A59"], [0.5, "#202833"], [1, "#1AAE86"]],
                        colorbar=dict(title="GEX / 1%<br>US$ mi"),
                        hovertemplate="Vencimento %{x}<br>Strike $%{y:.2f}<br>GEX: $%{z:.2f} mi<extra></extra>",
                    ))
                    heat_fig.add_hline(y=spot, line_color="#F5C451", line_dash="dash", annotation_text="Spot")
                    heat_fig.update_layout(
                        template="plotly_dark", title="Mapa strike × vencimento · GEX estimado",
                        xaxis_title="Vencimento", yaxis_title="Strike", height=460,
                        margin=dict(l=20, r=20, t=58, b=20),
                    )
                    st.plotly_chart(heat_fig, use_container_width=True, config={"displayModeBar": True})
                    st.caption("Matriz agregada dos contratos disponíveis na cadeia atual; strikes fora de ±15% do spot e os de menor exposição foram omitidos para leitura.")

        overview_cols = st.columns([1.2, 1])
        with overview_cols[0]:
            st.markdown("##### Mapa de níveis")
            levels_rows = []
            for label, item, side in (
                ("Call wall estimada", result.get("call_wall"), "potencial concentração de calls"),
                ("Gamma flip estimado", {"strike": flip} if flip else None, "transição do GEX modelado"),
                ("Put wall estimada", result.get("put_wall"), "potencial concentração de puts"),
            ):
                level = (item or {}).get("strike")
                if level:
                    levels_rows.append({"Nível": label, "Preço": f"${float(level):.2f}", "Distância do spot": f"{(float(level) / spot - 1) * 100:+.2f}%", "Leitura": side})
            if levels_rows:
                st.dataframe(pd.DataFrame(levels_rows), hide_index=True, use_container_width=True)
            else:
                st.info("A cadeia não formou níveis de concentração confiáveis.")
        with overview_cols[1]:
            st.markdown("##### Vencimentos no modelo")
            expiry_view = result["by_expiration"].copy()
            expiry_view["gex_usd_1pct"] = expiry_view["gex_usd_1pct"] / 1e6
            expiry_view = expiry_view.rename(columns={"expiration": "Vencimento", "gex_usd_1pct": "GEX / 1% (US$ mi)", "open_interest": "OI"})
            st.dataframe(expiry_view, hide_index=True, use_container_width=True)
        st.markdown("##### Como interpretar")
        st.markdown(
            "- **GEX positivo/negativo** descreve a convenção hipotética de hedge; não prevê direção.\n"
            "- **Call/put wall e flip** são níveis calculados da cadeia atual e mudam quando OI, IV, spot ou vencimentos mudam.\n"
            "- **Volume/OI** mede atividade relativa, mas não informa sozinho compra/venda, abertura/fechamento ou agressor.\n"
            "- Use a reação do preço, liquidez e contexto macro como confirmação independente."
        )

    with tab_history:
        st.markdown("#### Evolução dos últimos pregões registrados")
        if not history_rows:
            st.info("Ainda não há histórico. Atualize a cadeia em pregões diferentes para começar a formar a série; o Yahoo não fornece aqui a cadeia completa retroativa.")
        else:
            history_df = pd.DataFrame(history_rows).sort_values("market_date")
            hist_fig = make_subplots(specs=[[{"secondary_y": True}]])
            hist_fig.add_trace(go.Bar(x=history_df["market_date"], y=history_df["net_gex_usd_1pct"].astype(float) / 1e6, name="GEX líquido / 1% (US$ mi)", marker_color=["#21C997" if float(value) >= 0 else "#FF5A67" for value in history_df["net_gex_usd_1pct"]]))
            hist_fig.add_trace(go.Scatter(x=history_df["market_date"], y=history_df["spot"], name=f"{underlying} spot (US$)", mode="lines+markers", line=dict(color="#F5C451", width=2)), secondary_y=True)
            hist_fig.update_layout(template="plotly_dark", title=f"Snapshot diário · GEX modelado e {underlying}", height=400, margin=dict(l=15, r=15, t=50, b=15), hovermode="x unified")
            hist_fig.update_yaxes(title_text="GEX / 1% (US$ mi)", secondary_y=False)
            hist_fig.update_yaxes(title_text=f"{underlying} (US$)", secondary_y=True)
            st.plotly_chart(hist_fig, use_container_width=True, config={"displayModeBar": False})
            history_table = history_df[["market_date", "spot", "net_gex_usd_1pct", "gamma_flip", "call_wall", "put_wall", "option_count", "source"]].copy()
            history_table["net_gex_usd_1pct"] = history_table["net_gex_usd_1pct"].map(lambda value: f"${float(value) / 1e6:,.2f} mi")
            for column in ("spot", "gamma_flip", "call_wall", "put_wall"):
                history_table[column] = history_table[column].map(lambda value: f"${float(value):.2f}" if value is not None and pd.notna(value) else "—")
            history_table = history_table.rename(columns={"market_date": "Pregão", "spot": underlying, "net_gex_usd_1pct": "GEX / 1%", "gamma_flip": "Flip", "call_wall": "Call wall", "put_wall": "Put wall", "option_count": "Séries", "source": "Fonte"})
            st.dataframe(history_table, hide_index=True, use_container_width=True)

        st.markdown("#### Mudança de open interest entre snapshots")
        chain_snapshots = [row for row in (stored_history or []) if isinstance(row, dict) and row.get("chain_oi")]
        chain_snapshots.sort(key=lambda row: (str(row.get("market_date", "")), str(row.get("observed_at", ""))))
        if len(chain_snapshots) < 2:
            st.info("A comparação de OI começa após dois snapshots com cadeia. Os recortes detalhados são mantidos por até 15 coletas; não há recuperação retroativa gratuita da cadeia histórica.")
        else:
            from execution.gamma_history import compare_chain_open_interest

            previous_chain, current_chain = chain_snapshots[-2], chain_snapshots[-1]
            oi_changes = compare_chain_open_interest(current_chain["chain_oi"], previous_chain["chain_oi"])
            st.caption(f"Comparando {previous_chain['market_date']} → {current_chain['market_date']} · apenas strikes próximos ao spot presentes nos dois snapshots. Variação de OI não revela lado agressor, abertura/fechamento líquido por negócio ou direção institucional.")
            if oi_changes:
                oi_table = pd.DataFrame(oi_changes)
                oi_table["delta_pct"] = oi_table["delta_pct"].map(lambda value: f"{value:+.1f}%" if value is not None else "—")
                oi_table["delta_oi"] = oi_table["delta_oi"].map(lambda value: f"{value:+,.0f}")
                oi_table["current_oi"] = oi_table["current_oi"].map(lambda value: f"{value:,.0f}")
                oi_table["previous_oi"] = oi_table["previous_oi"].map(lambda value: f"{value:,.0f}")
                oi_table["strike"] = oi_table["strike"].map(lambda value: f"${value:.2f}")
                oi_table = oi_table.rename(columns={"expiration": "Vencimento", "strike": "Strike", "side": "Lado", "current_oi": "OI atual", "previous_oi": "OI anterior", "delta_oi": "Variação OI", "delta_pct": "Variação %"})
                oi_table["Lado"] = oi_table["Lado"].str.upper()
                st.dataframe(oi_table.head(30), hide_index=True, use_container_width=True)
            else:
                st.info("Os snapshots não têm contratos comparáveis em comum na faixa selecionada.")

    with tab_chain:
        st.markdown("#### Cadeia atual · Yahoo Finance")
        st.caption("Snapshot da consulta atual; não é histórico de negócios. OI pode ter defasagem, volume não identifica agressor e Greeks/GEX são estimados localmente.")
        chain = options_frame.copy()
        if chain.empty:
            st.info("A cadeia atual não contém contratos utilizáveis.")
        else:
            st.markdown("##### Put/Call por vencimento")
            oi_by_side = options_frame.pivot_table(index="expiration", columns="side", values="open_interest", aggfunc="sum", fill_value=0)
            volume_by_side = options_frame.pivot_table(index="expiration", columns="side", values="volume", aggfunc="sum", fill_value=0)
            for frame in (oi_by_side, volume_by_side):
                for side in ("call", "put"):
                    if side not in frame.columns:
                        frame[side] = 0.0
            pcr_rows = []
            for expiry in sorted(options_frame["expiration"].astype(str).unique()):
                call_oi = float(oi_by_side.loc[expiry, "call"]) if expiry in oi_by_side.index else 0.0
                put_oi = float(oi_by_side.loc[expiry, "put"]) if expiry in oi_by_side.index else 0.0
                call_vol = float(volume_by_side.loc[expiry, "call"]) if expiry in volume_by_side.index else 0.0
                put_vol = float(volume_by_side.loc[expiry, "put"]) if expiry in volume_by_side.index else 0.0
                pcr_rows.append({
                    "Vencimento": expiry,
                    "OI calls": call_oi,
                    "OI puts": put_oi,
                    "PCR OI": put_oi / call_oi if call_oi else np.nan,
                    "Volume calls": call_vol if options_frame["volume"].notna().any() else np.nan,
                    "Volume puts": put_vol if options_frame["volume"].notna().any() else np.nan,
                    "PCR volume": put_vol / call_vol if call_vol and options_frame["volume"].notna().any() else np.nan,
                })
            pcr_table = pd.DataFrame(pcr_rows)
            st.dataframe(
                pcr_table,
                hide_index=True,
                use_container_width=True,
                column_config={
                    "OI calls": st.column_config.NumberColumn(format="localized"),
                    "OI puts": st.column_config.NumberColumn(format="localized"),
                    "PCR OI": st.column_config.NumberColumn(format="%.2f"),
                    "Volume calls": st.column_config.NumberColumn(format="localized"),
                    "Volume puts": st.column_config.NumberColumn(format="localized"),
                    "PCR volume": st.column_config.NumberColumn(format="%.2f"),
                },
            )
            st.caption("PCR = puts / calls. OI representa contratos em aberto; volume é atividade da sessão reportada pela fonte. Nenhum dos dois determina sozinho direção compradora/vendedora.")

            chain["volume_oi_pct"] = np.where(chain["open_interest"] > 0, chain["volume"] / chain["open_interest"] * 100, np.nan)
            chain["gex_millions"] = chain["signed_gex"] / 1e6
            expiry_options = sorted(chain["expiration"].astype(str).unique())
            chosen_expiry = st.selectbox("Vencimento", expiry_options, key=f"{underlying.lower()}_gamma_chain_expiry")
            chain = chain[chain["expiration"].astype(str) == chosen_expiry].copy()
            chain = chain.rename(columns={"side": "Lado", "strike": "Strike", "bid": "Bid", "ask": "Ask", "last_trade_date": "Último negócio", "open_interest": "Open interest", "volume": "Volume", "volume_oi_pct": "Volume / OI %", "iv": "IV (fonte)", "gamma": "Gamma estimada", "gex_millions": "GEX / 1% (US$ mi)"})
            chain["Lado"] = chain["Lado"].str.upper()
            st.dataframe(chain[["Lado", "Strike", "Bid", "Ask", "Volume", "Open interest", "Volume / OI %", "IV (fonte)", "Gamma estimada", "GEX / 1% (US$ mi)", "Último negócio"]], hide_index=True, use_container_width=True)
            iv_fig = go.Figure()
            for side, color in (("call", "#21C997"), ("put", "#A879FF")):
                side_frame = options_frame[(options_frame["expiration"].astype(str) == chosen_expiry) & (options_frame["side"] == side)]
                if not side_frame.empty:
                    iv_fig.add_trace(go.Scatter(x=side_frame["strike"], y=side_frame["iv"] * 100, mode="lines+markers", name=side.title(), line=dict(color=color, width=2)))
            iv_fig.add_vline(x=spot, line_color="#F5C451", line_dash="dot", annotation_text="Spot")
            iv_fig.update_layout(template="plotly_dark", title=f"Volatilidade implícita por strike · {chosen_expiry}", xaxis_title="Strike (US$)", yaxis_title="IV (%)", height=360, margin=dict(l=15, r=15, t=50, b=15))
            st.plotly_chart(iv_fig, use_container_width=True, config={"displayModeBar": False})

            st.markdown("##### Superfície de volatilidade implícita")
            surface_side = st.selectbox("Lado da cadeia", ["call", "put"], format_func=lambda value: "Calls" if value == "call" else "Puts", key=f"{underlying.lower()}_gamma_iv_surface_side")
            surface_data = options_frame[
                (options_frame["side"] == surface_side)
                & pd.to_numeric(options_frame["iv"], errors="coerce").gt(0)
            ].copy()
            if surface_data.empty:
                st.info("A fonte não trouxe IV suficiente para construir a superfície deste lado.")
            else:
                surface_data["iv_pct"] = pd.to_numeric(surface_data["iv"], errors="coerce") * 100
                iv_matrix = surface_data.pivot_table(index="strike", columns="expiration", values="iv_pct", aggfunc="mean").sort_index()
                if iv_matrix.shape[0] < 2 or iv_matrix.shape[1] < 2:
                    st.info("São necessários ao menos dois strikes e dois vencimentos com IV para visualizar a superfície.")
                else:
                    expiry_labels = sorted(iv_matrix.columns.astype(str))
                    iv_matrix = iv_matrix.reindex(columns=expiry_labels)
                    surface_fig = go.Figure(go.Surface(
                        x=list(range(len(expiry_labels))),
                        y=iv_matrix.index.astype(float).tolist(),
                        z=iv_matrix.to_numpy(),
                        customdata=np.tile(np.array(expiry_labels, dtype=object), (len(iv_matrix.index), 1)),
                        colorscale="Viridis",
                        colorbar=dict(title="IV (%)"),
                        connectgaps=False,
                        hovertemplate="Vencimento %{customdata}<br>Strike $%{y:.2f}<br>IV %{z:.1f}%<extra></extra>",
                    ))
                    surface_fig.update_layout(
                        template="plotly_dark", title=f"IV por strike e vencimento · {surface_side.upper()}",
                        scene=dict(
                            xaxis=dict(title="Vencimento", tickvals=list(range(len(expiry_labels))), ticktext=expiry_labels),
                            yaxis=dict(title="Strike (US$)"), zaxis=dict(title="IV (%)"),
                        ),
                        height=520, margin=dict(l=10, r=10, t=55, b=10),
                    )
                    st.plotly_chart(surface_fig, use_container_width=True, config={"displayModeBar": True})
                    st.caption("Superfície calculada da IV reportada na cadeia atual; não é histórico de volatilidade. Lacunas indicam strikes sem IV utilizável.")

    with tab_tradingview:
        st.caption(f"Gráfico nativo do TradingView · {underlying} · linha · intervalo de 5 min · janela de 5 dias.")
        st.caption("A sessão estendida pode ser habilitada nas configurações do gráfico quando houver dados para o símbolo. A disponibilidade de overnight depende da cobertura do TradingView.")
        tradingview_config = json.dumps({
            "autosize": True,
            "symbol": "AMEX:EWZ" if underlying == "EWZ" else "NASDAQ:QQQ",
            "interval": "5",
            "range": "5D",
            "timezone": "America/New_York",
            "theme": "dark",
            "style": "2",
            "locale": "br",
            "allow_symbol_change": False,
            "hide_side_toolbar": True,
            "hide_top_toolbar": False,
            "hide_legend": False,
            "hide_volume": False,
            "withdateranges": True,
            "details": False,
            "calendar": False,
            "save_image": False,
            "support_host": "https://www.tradingview.com",
        })
        tradingview_html = f"""
        <div class="tradingview-widget-container" style="height:680px;width:100%">
          <div class="tradingview-widget-container__widget" style="height:calc(100% - 30px);width:100%"></div>
          <div class="tradingview-widget-copyright" style="font-size:11px;color:#94a3b8;padding-top:5px">
            <a href="https://www.tradingview.com/symbols/{'AMEX-EWZ' if underlying == 'EWZ' else 'NASDAQ-QQQ'}/" rel="noopener nofollow" target="_blank" style="color:#70D7CE">{underlying} chart</a> by TradingView
          </div>
          <script type="text/javascript" src="https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js" async>
            {tradingview_config}
          </script>
        </div>
        """
        components.html(tradingview_html, height=700, scrolling=False)
        st.info("Este widget não entrega candles ao dashboard: o gráfico combinado com perfil GEX e níveis calculados continua na aba **Perfil GEX + preço**. Os widgets TradingView podem ter cotações de ações/ETFs com atraso e não exportam dados.")

    from execution.gamma_zones import build_price_zone_levels

    def add_gamma_overlay(fig, x_start, x_end, reference_price, subplot=False):
        # Freeze selected strikes to the spot used for this options-chain snapshot.
        zones = build_price_zone_levels(result, float(result.get("spot") or reference_price))

        def add_trace(trace):
            fig.add_trace(trace, row=1, col=1) if subplot else fig.add_trace(trace)

        def add_level(value, name, color, dash, hover_label=None):
            try:
                level = float(value)
                if not np.isfinite(level) or level <= 0:
                    return
            except (TypeError, ValueError):
                return
            add_trace(go.Scatter(
                x=[x_start, x_end], y=[level, level], mode="lines", name=name,
                line=dict(color=color, width=1.5, dash=dash),
                hovertemplate=f"{hover_label or name}: $%{{y:.2f}}<extra></extra>",
            ))

        last_close = (st.session_state.get("ewz_gamma_price_history") or {}).get("last_close")
        add_level(last_close, f"Último fechamento · ${float(last_close):.2f}" if last_close else "Último fechamento", "#F5C451", "solid")
        motor_quote = st.session_state.get("ewz_gamma_quote") or {}
        add_level(motor_quote.get("price"), "Cotação do motor", "#AAB4C3", "dot")
        add_level(result.get("gamma_flip"), "Gamma flip estimado", "#B49AFF", "dash")
        for key, label, color in (("call_wall", "Call wall estimada", "#F5A742"), ("put_wall", "Put wall estimada", "#F27886")):
            add_level((result.get(key) or {}).get("strike"), label, color, "dashdot")

        for zone_key, label, color, fill in (
            ("defense", "Defesa / amortecimento potencial · GEX +", "#21C997", "rgba(33,201,151,0.12)"),
            ("acceleration", "Aceleração potencial · GEX -", "#FF5A67", "rgba(255,90,103,0.12)"),
        ):
            levels = zones[zone_key]
            line_x, line_y, hover = [], [], []
            for zone in levels:
                width = zone["price"] * 0.0035
                if subplot:
                    fig.add_hrect(y0=zone["price"] - width, y1=zone["price"] + width, fillcolor=fill, line_width=0, layer="below", row=1, col=1)
                else:
                    fig.add_hrect(y0=zone["price"] - width, y1=zone["price"] + width, fillcolor=fill, line_width=0, layer="below")
                line_x.extend([x_start, x_end, None])
                line_y.extend([zone["price"], zone["price"], None])
                hover.extend([
                    f"{label}<br>Strike ${zone['price']:.2f}<br>GEX/1% ${zone['gex_usd_1pct'] / 1e6:.2f} mi",
                    f"{label}<br>Strike ${zone['price']:.2f}<br>GEX/1% ${zone['gex_usd_1pct'] / 1e6:.2f} mi",
                    "",
                ])
            if line_x:
                add_trace(go.Scatter(
                    x=line_x, y=line_y, mode="lines", name=label, line=dict(color=color, width=1.6, dash="dot"),
                    connectgaps=False, text=hover, hovertemplate="%{text}<extra></extra>",
                ))

    with tab_intraday:
        intraday_bundle = st.session_state.get("ewz_gamma_intraday") or {}
        intraday = intraday_bundle.get("bars")
        intraday_provider = str(intraday_bundle.get("source") or "Yahoo Finance chart")
        if intraday is None or intraday.empty:
            st.warning(f"Intraday indisponível: {st.session_state.get('ewz_gamma_intraday_error', 'use Atualizar GEX + intraday para buscar as barras do motor.')}")
        else:
            bars = intraday.copy()
            chart_index = pd.DatetimeIndex(pd.to_datetime(bars.index))
            if chart_index.tz is None:
                chart_index = chart_index.tz_localize("America/Sao_Paulo")
            chart_index = chart_index.tz_convert("America/New_York")
            bars.index = chart_index
            bars = bars.dropna(subset=["close"])
            if bars.empty:
                st.info("O motor ainda não trouxe barras para a sessão mais recente.")
            else:
                last_bar = bars.iloc[-1]
                intraday_price = float(last_bar["close"])
                close_ref = (st.session_state.get("ewz_gamma_price_history") or {}).get("last_close")
                current_cols = st.columns(4)
                current_cols[0].metric(f"{underlying} · última barra 5m", f"${intraday_price:.2f}")
                current_cols[1].metric("Fechamento anterior", f"${float(close_ref):.2f}" if close_ref else "--")
                current_cols[2].metric("Regime GEX", "Positivo" if result["net_gex_usd_1pct"] >= 0 else "Negativo")
                current_cols[3].metric("Barra mais recente · NY", bars.index[-1].strftime("%H:%M %Z"))
                latest_age_minutes = max(0.0, (datetime.now(ZoneInfo("America/New_York")) - bars.index[-1].to_pydatetime()).total_seconds() / 60)
                provider_label = intraday_provider

                intraday_fig = make_subplots(
                    rows=2, cols=3,
                    specs=[[{}, {}, {}], [None, {}, None]],
                    shared_yaxes="rows",
                    column_widths=[0.24, 0.59, 0.17],
                    row_heights=[0.78, 0.22],
                    horizontal_spacing=0.018,
                    vertical_spacing=0.035,
                )
                visible_low = min(float(bars["low"].min()), intraday_price * 0.92)
                visible_high = max(float(bars["high"].max()), intraday_price * 1.08)
                profile = strike_data[
                    strike_data["strike"].between(visible_low, visible_high)
                ].copy()
                profile["gex_millions"] = profile["gex_usd_1pct"] / 1e6
                profile_scale = max(1.0, float(profile["gex_millions"].abs().max())) if not profile.empty else 1.0
                profile_colors = ["#A879FF" if value >= 0 else "#F05B68" for value in profile["gex_millions"]]
                intraday_fig.add_trace(go.Bar(
                    x=profile["gex_millions"], y=profile["strike"], orientation="h",
                    marker_color=profile_colors, opacity=0.9, name="GEX líquido / 1%",
                    customdata=np.column_stack([
                        profile["call_gex"] / 1e6,
                        profile["put_gex"] / 1e6,
                        profile["open_interest"],
                    ]),
                    hovertemplate=(
                        "Strike $%{y:.2f}<br>GEX líquido: $%{x:.2f} mi"
                        "<br>Calls: $%{customdata[0]:.2f} mi"
                        "<br>Puts: $%{customdata[1]:.2f} mi"
                        "<br>OI: %{customdata[2]:,.0f}<extra></extra>"
                    ),
                ), row=1, col=1)
                intraday_fig.add_vline(x=0, line_color="#718096", line_width=1, row=1, col=1)
                line_x, line_y, previous_stamp = [], [], None
                for stamp, value in zip(bars.index, bars["close"]):
                    if previous_stamp is not None and stamp - previous_stamp > pd.Timedelta(minutes=10):
                        line_x.append(None)
                        line_y.append(None)
                    line_x.append(stamp)
                    line_y.append(float(value))
                    previous_stamp = stamp
                intraday_fig.add_trace(go.Scatter(
                    x=line_x, y=line_y, mode="lines", name=f"{underlying} · linha 5 min",
                    line=dict(color="#70D7CE", width=2.6), connectgaps=False,
                    hovertemplate=f"%{{x|%d/%m/%Y %H:%M %Z}}<br>{underlying}: $%{{y:.2f}}<extra></extra>",
                ), row=1, col=2)
                for session_label, marker_color in (("Pré-mercado", "#F5A742"), ("Pós-mercado", "#A879FF"), ("Overnight (barra fornecida pela fonte)", "#43C6D8")):
                    session_bars = bars[bars["session"] == session_label] if "session" in bars else bars.iloc[0:0]
                    if not session_bars.empty:
                        intraday_fig.add_trace(go.Scatter(
                            x=session_bars.index, y=session_bars["close"], mode="markers", name=session_label,
                            marker=dict(color=marker_color, size=5),
                            hovertemplate=f"{session_label}<br>%{{x|%d/%m %H:%M %Z}}<br>{underlying}: $%{{y:.2f}}<extra></extra>",
                        ), row=1, col=2)
                if "vwap_d" in bars:
                    intraday_fig.add_trace(go.Scatter(x=bars.index, y=bars["vwap_d"], mode="lines", name="VWAP sessão regular", line=dict(color="#63B3ED", width=1.5)), row=1, col=2)
                volume_colors = ["#21C997" if row.close >= row.open else "#FF5A67" for row in bars.itertuples()]
                intraday_fig.add_trace(go.Bar(x=bars.index, y=bars["volume"], name="Volume", marker_color=volume_colors, opacity=0.65), row=2, col=2)

                levels = []
                for key, label, color, dash in (
                    ("call_wall", "Call wall · GEX calls", "#F5A742", "dash"),
                    ("put_wall", "Put wall · GEX puts", "#43C6D8", "dash"),
                ):
                    level = (result.get(key) or {}).get("strike")
                    if level:
                        levels.append((label, float(level), color, dash))
                if flip is not None:
                    levels.append(("Gamma flip", float(flip), "#E5B94C", "dashdot"))
                if not profile.empty:
                    positive_profile = profile[profile["gex_usd_1pct"] > 0]
                    negative_profile = profile[profile["gex_usd_1pct"] < 0]
                    if not positive_profile.empty:
                        row = positive_profile.loc[positive_profile["gex_usd_1pct"].idxmax()]
                        levels.append(("Maior GEX +", float(row["strike"]), "#21C997", "dot"))
                    if not negative_profile.empty:
                        row = negative_profile.loc[negative_profile["gex_usd_1pct"].idxmin()]
                        levels.append(("Maior GEX -", float(row["strike"]), "#F05B68", "dot"))
                levels.append((f"{underlying} · última barra", intraday_price, "#F5C451", "solid"))
                deduped_levels = {}
                for label, level, color, dash in levels:
                    if visible_low <= level <= visible_high:
                        key = round(level, 2)
                        if key in deduped_levels:
                            deduped_levels[key][0] += f" / {label}"
                        else:
                            deduped_levels[key] = [label, level, color, dash]
                for label, level, color, dash in deduped_levels.values():
                    intraday_fig.add_hline(y=level, line_color=color, line_dash=dash, line_width=1.25, row=1, col=2)
                    intraday_fig.add_annotation(
                        x=0.03, xref="x3 domain", y=level, yref="y3", text=f"{label}<br>${level:.2f}",
                        showarrow=False, xanchor="left", align="left",
                        bgcolor="rgba(12,16,22,0.94)", bordercolor=color, borderwidth=1, borderpad=4,
                        font=dict(size=9, color="#E8EDF5"),
                    )
                for zone_key, color in (("defense", "rgba(33,201,151,0.10)"), ("acceleration", "rgba(240,91,104,0.10)")):
                    for zone in build_price_zone_levels(result, intraday_price)[zone_key]:
                        level = zone["price"]
                        if visible_low <= level <= visible_high:
                            band = level * 0.002
                            intraday_fig.add_hrect(y0=level - band, y1=level + band, fillcolor=color, line_width=0, layer="below", row=1, col=2)
                intraday_fig.update_layout(
                    template="plotly_dark", title=f"{underlying} intraday · perfil GEX por strike e níveis da cadeia",
                    height=720, margin=dict(l=20, r=20, t=58, b=20), hovermode="x unified",
                    legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
                )
                intraday_fig.update_xaxes(title_text="GEX / 1% (US$ mi)", zeroline=True, range=[-profile_scale * 1.15, profile_scale * 1.15], row=1, col=1)
                intraday_fig.update_xaxes(rangeslider_visible=False, row=1, col=2)
                intraday_fig.update_xaxes(rangeslider_visible=True, row=2, col=2)
                intraday_fig.update_xaxes(visible=False, row=1, col=3)
                intraday_fig.update_yaxes(title_text="Strike (US$)", range=[visible_low, visible_high], row=1, col=1)
                intraday_fig.update_yaxes(title_text=f"Preço {underlying} (US$)", range=[visible_low, visible_high], row=1, col=2)
                intraday_fig.update_yaxes(showticklabels=False, range=[visible_low, visible_high], row=1, col=3)
                intraday_fig.update_yaxes(title_text="Volume", row=2, col=2)
                st.plotly_chart(intraday_fig, use_container_width=True, config={"displayModeBar": True, "scrollZoom": True})
                source_note = intraday_bundle.get("source_note")
                st.caption(f"Intraday: {provider_label} · linha de 5 min · {bars.index[0].strftime('%d/%m %H:%M')}–{bars.index[-1].strftime('%d/%m %H:%M')} NY · última barra há {latest_age_minutes:.0f} min. Pré/pós-mercado e overnight aparecem quando fornecidos pelo Yahoo; as zonas são da última cadeia e ficam fixas até nova atualização. {source_note or ''}")
                st.caption("Defesa/amortecimento (GEX +) e aceleração (GEX -) dependem da convenção de posicionamento; o open interest pode ser do pregão anterior. Confirme reação do preço e liquidez, não opere apenas pelo nível.")
    with tab_price:
        price_bundle = st.session_state.get("ewz_gamma_price_history") or {}
        price_history = price_bundle.get("history")
        if price_history is None or price_history.empty:
            st.warning(f"Histórico de preço indisponível: {st.session_state.get('ewz_gamma_history_error', 'carregue os dados novamente para tentar buscar o histórico diário.')}")
        else:
            last_close = float(price_bundle["last_close"])
            x_start = price_history.index[0]
            x_end = price_history.index[-1]
            price_fig = go.Figure()
            price_fig.add_trace(go.Scatter(
                x=price_history.index, y=price_history["Close"], mode="lines", name=f"Fechamento diário {underlying}",
                line=dict(color="#E5EAF2", width=2),
                hovertemplate="%{x|%d/%m/%Y}<br>Fechamento: $%{y:.2f}<extra></extra>",
            ))

            add_gamma_overlay(price_fig, x_start, x_end, last_close)

            price_fig.update_layout(
                template="plotly_dark", title=f"{underlying} · último fechamento e níveis estimados da cadeia de opções",
                xaxis_title="Pregão", yaxis_title=f"Preço do {underlying} (US$)", height=560,
                margin=dict(l=20, r=20, t=58, b=20), hovermode="x unified",
                legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
            )
            price_fig.update_xaxes(rangeslider_visible=True)
            st.plotly_chart(price_fig, use_container_width=True, config={"displayModeBar": True, "scrollZoom": True})
            motor_price = (st.session_state.get("ewz_gamma_quote") or {}).get("price")
            st.caption(f"Último fechamento completo: ${last_close:.2f} em {price_bundle.get('last_close_date')} · {price_bundle.get('source', 'histórico diário')} · cotação do motor: ${float(motor_price):.2f}." if motor_price else f"Último fechamento completo: ${last_close:.2f} em {price_bundle.get('last_close_date')} · {price_bundle.get('source', 'histórico diário')} · cotação atual do motor indisponível.")
            st.caption("GEX + = hipótese de amortecimento/defesa; GEX - = hipótese de aceleração. Os strikes são níveis fixos da cadeia consultada, não suportes ou resistências garantidos.")
    with tab_scenarios:
        curve = go.Figure()
        curve.add_trace(go.Scatter(x=profile_data["spot_scenario"], y=profile_data["gex_usd_1pct"] / 1e6, mode="lines", name="GEX projetado", line=dict(color="#57C7C2", width=2.5), fill="tozeroy", fillcolor="rgba(87,199,194,0.12)"))
        curve.add_hline(y=0, line_color="#8792A2", line_width=1)
        curve.add_vline(x=spot, line_color="#F5C451", annotation_text=f"{underlying} referência")
        if flip is not None:
            curve.add_vline(x=flip, line_color="#B49AFF", line_dash="dash", annotation_text="Flip estimado")
        curve.update_layout(template="plotly_dark", title=f"Como o GEX estimado muda em cenários de preço · {underlying}", xaxis_title=f"Preço hipotético do {underlying}", yaxis_title="GEX (US$ milhões / 1%)", height=420, margin=dict(l=20, r=20, t=55, b=20))
        st.plotly_chart(curve, use_container_width=True, config={"displayModeBar": False})
        st.caption("Curva de cenário recalcula gamma via Black-Scholes usando IV e prazo informados pela fonte; é uma aproximação, especialmente para opções americanas e vencimento no mesmo dia.")
    if result.get("notes"):
        with st.expander("Cobertura e avisos da fonte"):
            for note in result["notes"]:
                st.write(f"- {note}")


def pagina_terminal_b3():
    """Radar setorial de ações, ETFs e BDRs listados na B3."""
    from execution.terminal_b3 import ASSET_UNIVERSE, build_macro_context, market_read

    st.title("Terminal B3")
    st.caption("Ações, ETFs e BDRs negociados na B3 · desempenho por pregões, força relativa e amplitude de mercado")
    button_col, info_col = st.columns([1, 3])
    with button_col:
        refresh = st.button("Carregar / atualizar dados", type="primary", use_container_width=True, key="terminal_b3_refresh")
    with info_col:
        st.caption("Universo inicial representativo, priorizando ativos líquidos. Histórico diário ajustado · Yahoo Finance · janela móvel de 4 meses.")

    if refresh:
        _fetch_terminal_b3_report_cached.clear()
    report = st.session_state.get("terminal_b3_report")
    if refresh or report is None:
        with st.spinner("Carregando histórico diário dos ativos da B3..."):
            try:
                report = _fetch_terminal_b3_report_cached()
                st.session_state["terminal_b3_report"] = report
            except Exception as exc:
                st.error(f"Não foi possível carregar o Terminal B3: {exc}")
                report = None
    if not report or not report.get("rows"):
        st.info("Os dados ainda não foram carregados ou a fonte não retornou histórico. Use o botão para tentar novamente.")
        return

    coverage = report.get("coverage") or {}
    benchmark = report.get("benchmark") or {}
    st.caption(f"Última sessão recebida: {report.get('latest_session') or 'indisponível'} · BOVA11: {benchmark.get('weekly'):+.2f}% na semana" if benchmark.get("weekly") is not None else f"Última sessão recebida: {report.get('latest_session') or 'indisponível'} · benchmark BOVA11 sem histórico suficiente")
    st.caption(f"Cobertura da amostra: {coverage.get('available', 0)}/{coverage.get('universe', len(ASSET_UNIVERSE))} ativos · recebimento {report.get('updated_at', 'horário indisponível')} · retornos em fechamento ajustado")
    if report.get("missing_assets"):
        st.warning("Sem histórico retornado para: " + ", ".join(report["missing_assets"]) + ". Esses ativos foram excluídos dos rankings.")
    if report.get("errors"):
        st.warning("A fonte teve falhas parciais; ativos ausentes não entram nos rankings. " + " | ".join(report["errors"][:2]))

    st.markdown("### Leitura do mercado")
    for sentence in market_read(report):
        st.markdown(f"- {sentence}")

    try:
        macro_snapshot = get_global_markets_data()
        macro_context = build_macro_context(
            macro_snapshot,
            build_di_brasil_regime(macro_snapshot),
            fetch_app_state_cached("fluxo_estrangeiro_b3"),
        )
    except Exception:
        macro_snapshot = None
        macro_context = build_macro_context(None, None, None)
    st.markdown("### Contexto dos fatores")
    render_live_market_context("Fatores ao vivo · confirmação intradiária", (
        ("EWZ", ("EWZ",), "price"),
        ("USD/BRL", ("BRL=X", "USDBRL"), "price"),
        ("Brent", ("BZ=F", "Brent"), "price"),
        ("Treasury 10Y", ("^TNX", "US 10Y (Yield)", "US10Y"), "yield"),
    ))
    macro_age_seconds = _global_market_payload_age_seconds(macro_snapshot)
    macro_age = format_age(macro_age_seconds) if macro_age_seconds is not None else "idade desconhecida"
    st.caption(f"Snapshot global: {macro_age}. Leitura contextual, não causal: cotações e fluxo podem ter horários diferentes dos fechamentos usados no ranking.")
    if macro_age_seconds is not None and macro_age_seconds > 15 * 60:
        st.warning("O snapshot global tem mais de 15 minutos; use os fatores macro apenas como contexto atrasado.")
    factor_rows = []
    for label, quote in macro_context["quotes"].items():
        if quote:
            factor_rows.append({
                "Fator": label,
                "Variação informada": f"{quote['change']:+.2f}%",
                "Fonte": quote.get("source") or "Mercados Globais",
                "Base": quote.get("change_basis") or "base não informada",
                "Observado": quote.get("source_timestamp") or quote.get("updated_at") or "horário não informado",
            })
    if macro_context.get("di_regime"):
        factor_rows.append({
            "Fator": "Curva DI",
            "Variação informada": str(macro_context["di_regime"]),
            "Fonte": "Snapshot global",
            "Base": "movimento informado da curva DI",
            "Observado": "mesma data-base do snapshot global",
        })
    if macro_context.get("flow_5d_millions") is not None:
        factor_rows.append({
            "Fator": f"Fluxo estrangeiro · {macro_context['flow_observations']} observações até {macro_context.get('flow_latest_date') or 'data indisponível'}",
            "Variação informada": f"R$ {macro_context['flow_5d_millions']:+.1f} mi acumulados",
            "Fonte": "Fluxo estrangeiro B3",
            "Base": "soma das observações mais recentes disponíveis",
            "Observado": "série diária, não intradiária",
        })
    if factor_rows:
        st.dataframe(pd.DataFrame(factor_rows), hide_index=True, use_container_width=True)
    else:
        st.info("DI, dólar, Brent e fluxo ainda não têm observações suficientes no snapshot compartilhado.")

    st.markdown("### Quant fundamentalista · lucro líquido x cotação")
    stock_assets = [asset for asset in ASSET_UNIVERSE if asset["class"] == "Ação"]
    with st.form("terminal_b3_profit_price_form"):
        fundamental_controls = st.columns([2, 1, 1])
        selected_fundamental_asset = fundamental_controls[0].selectbox(
            "Ação",
            stock_assets,
            format_func=lambda asset: f"{asset['symbol']} · {asset['name']}",
            key="terminal_b3_fundamental_asset",
        )
        period_label = fundamental_controls[1].radio(
            "Frequência da DRE", ["Anual", "Trimestral"], horizontal=True,
            key="terminal_b3_fundamental_period",
        )
        load_fundamental = fundamental_controls[2].form_submit_button(
            "Gerar gráfico", type="primary", use_container_width=True,
        )
    fundamental_period = "annual" if period_label == "Anual" else "quarterly"
    fundamental_key = (selected_fundamental_asset["symbol"], fundamental_period)
    if load_fundamental:
        with st.spinner(f"Carregando DRE e histórico de {selected_fundamental_asset['symbol']}..."):
            try:
                result = _fetch_terminal_b3_profit_price_cached(
                    selected_fundamental_asset["symbol"],
                    selected_fundamental_asset["ticker"],
                    fundamental_period,
                    bool(_get_secret_value("BRAPI_API_KEY", "BRAPI_TOKEN")),
                )
                st.session_state["terminal_b3_profit_price"] = {"key": fundamental_key, "data": result}
            except Exception as exc:
                st.session_state["terminal_b3_profit_price"] = {"key": fundamental_key, "error": str(exc)}
    fundamental_state = st.session_state.get("terminal_b3_profit_price") or {}
    if fundamental_state.get("key") == fundamental_key:
        if fundamental_state.get("error"):
            st.warning(f"Não foi possível montar a comparação: {fundamental_state['error']}")
        else:
            fundamental_data = fundamental_state.get("data") or {}
            fundamental_rows = fundamental_data.get("rows") or []
            if fundamental_rows:
                import plotly.graph_objects as go
                from plotly.subplots import make_subplots

                period_end = [row["period_label"] for row in fundamental_rows]
                fig = make_subplots(specs=[[{"secondary_y": True}]])
                fig.add_trace(go.Scatter(
                    x=period_end,
                    y=[row["net_income"] / 1_000_000_000 for row in fundamental_rows],
                    mode="lines+markers",
                    name="Lucro líquido",
                    line={"color": "#57C7B6", "width": 3, "shape": "spline"},
                    marker={"size": 7},
                    customdata=[[row["period_end"], row["net_margin"]] for row in fundamental_rows],
                    hovertemplate="%{x}<br>Lucro: R$ %{y:.2f} bi<br>Fim do período: %{customdata[0]}<br>Margem líquida: %{customdata[1]:.1f}%<extra></extra>",
                ), secondary_y=False)
                priced_rows = [row for row in fundamental_rows if row.get("price") is not None]
                fig.add_trace(go.Scatter(
                    x=[row["period_label"] for row in priced_rows],
                    y=[row["price"] for row in priced_rows],
                    mode="lines+markers",
                    name="Cotação",
                    line={"color": "#C8B995", "width": 2.5, "shape": "spline"},
                    marker={"size": 6},
                    customdata=[[row["price_date"], row["period_end"]] for row in priced_rows],
                    hovertemplate="%{x}<br>Fechamento: R$ %{y:.2f}<br>Pregão usado: %{customdata[0]}<br>Fim do período: %{customdata[1]}<extra></extra>",
                ), secondary_y=True)
                fig.update_layout(
                    title=f"Lucro líquido x cotação · {selected_fundamental_asset['symbol']}",
                    template="plotly_dark",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="#0B1220",
                    font={"color": "#DCE5EF"},
                    height=430,
                    hovermode="x unified",
                    legend={"orientation": "h", "y": 1.12, "x": 0.02},
                    margin={"l": 65, "r": 65, "t": 75, "b": 45},
                )
                fig.update_xaxes(title_text="Período fiscal", gridcolor="#1E293B")
                fig.update_yaxes(title_text="Lucro líquido · R$ bilhões", secondary_y=False, gridcolor="#1E293B", zeroline=True, zerolinecolor="#475569")
                fig.update_yaxes(title_text="Cotação · R$ por ação", secondary_y=True, showgrid=False)
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
                basis = fundamental_data.get("consolidation")
                basis_label = {"consolidated": "consolidado", "individual": "individual"}.get(basis, "base não informada pela fonte")
                st.caption(
                    f"DRE: {fundamental_data.get('income_source', 'fonte não identificada')} · base {basis_label}. "
                    f"Cotação: {fundamental_data.get('price_source', 'fonte não identificada')}. "
                    "Preço é o último fechamento até o encerramento de cada período. Comparação histórica, não causalidade nem recomendação."
                )
                if fundamental_data.get("source_note"):
                    st.caption(fundamental_data["source_note"])
                fundamental_table = []
                for row in fundamental_rows:
                    fundamental_table.append({
                        "Período": row["period_label"],
                        "Lucro líquido · R$ bi": row["net_income"] / 1_000_000_000,
                        "Var. anual": f"{row['net_income_yoy']:+.1f}%" if row.get("net_income_yoy") is not None else "—",
                        "Margem líquida": f"{row['net_margin']:.1f}%" if row.get("net_margin") is not None else "—",
                        "Cotação · R$": f"{row['price']:.2f}" if row.get("price") is not None else "—",
                        "Pregão da cotação": row.get("price_date") or "sem preço alinhado",
                    })
                st.dataframe(pd.DataFrame(fundamental_table), use_container_width=True, hide_index=True)
            else:
                st.info("A fonte ainda não forneceu períodos suficientes para a comparação.")
    else:
        st.caption("Escolha uma ação e a frequência da demonstração; o histórico fundamentalista só é consultado ao clicar em Gerar gráfico.")

    sector_rows = report.get("sectors") or []
    asset_rows = report.get("rows") or []
    if sector_rows:
        st.markdown("### Rotação setorial")
        rotation_controls = st.columns([1, 1, 2])
        rotation_period = rotation_controls[0].radio(
            "Janela de desempenho", ["5 pregões", "21 pregões"], horizontal=True,
            key="terminal_b3_rotation_period",
        )
        rotation_sort = rotation_controls[1].selectbox(
            "Ordenar por", ["Retorno", "Força vs BOVA11", "Amplitude"],
            key="terminal_b3_rotation_sort",
        )
        period_key = "weekly" if rotation_period == "5 pregões" else "monthly"
        relative_key = "weekly_relative" if period_key == "weekly" else "monthly_relative"
        breadth_key = "weekly_breadth" if period_key == "weekly" else "monthly_breadth"
        leader_key = "weekly_leader_share" if period_key == "weekly" else "monthly_leader_share"
        sort_key = {"Retorno": period_key, "Força vs BOVA11": relative_key, "Amplitude": breadth_key}[rotation_sort]
        visible_sectors = sorted(
            sector_rows,
            key=lambda row: row.get(sort_key) if row.get(sort_key) is not None else -float("inf"),
            reverse=True,
        )
        max_abs_return = max((abs(row[period_key]) for row in visible_sectors if row.get(period_key) is not None), default=1) or 1
        for row in visible_sectors:
            value = row.get(period_key)
            breadth = row.get(breadth_key)
            relative = row.get(relative_key)
            concentration = row.get(leader_key)
            with st.container(border=True):
                name_col, chart_col, stats_col = st.columns([1.25, 2.5, 2])
                name_col.markdown(f"**{row['sector']}**")
                name_col.caption(f"{row['observations_5d' if period_key == 'weekly' else 'observations_21d']}/{row['assets']} papéis · {row['regime']}")
                if value is None:
                    chart_col.caption("Retorno indisponível")
                else:
                    width = min(100.0, abs(value) / max_abs_return * 100)
                    left_width = width if value < 0 else 0
                    right_width = width if value > 0 else 0
                    color = "#54a8ff" if value >= 0 else "#ff6268"
                    chart_col.markdown(
                        f'<div style="display:grid;grid-template-columns:1fr 2px 1fr;align-items:center;min-height:26px;">'
                        f'<div style="display:flex;justify-content:flex-end;height:10px;"><div style="width:{left_width:.1f}%;background:{color};border-radius:4px 0 0 4px;"></div></div>'
                        f'<div style="height:20px;background:#77818e;"></div>'
                        f'<div style="display:flex;justify-content:flex-start;height:10px;"><div style="width:{right_width:.1f}%;background:{color};border-radius:0 4px 4px 0;"></div></div>'
                        f'</div><div style="text-align:center;font-size:0.8rem;color:{color};font-weight:600;">{value:+.2f}% · {rotation_period}</div>',
                        unsafe_allow_html=True,
                    )
                stats_col.markdown(
                    f"Amplitude **{breadth:.0f}%**" if breadth is not None else "Amplitude **—**"
                )
                stats_col.caption(
                    f"vs BOVA11 {relative:+.2f} p.p. · concentração top 2 {concentration:.0f}%"
                    if relative is not None and concentration is not None
                    else f"vs BOVA11 {relative:+.2f} p.p." if relative is not None
                    else "Força relativa ou concentração indisponível"
                )
        st.caption("Retorno é média simples das ações classificadas no setor. Barras são normalizadas dentro da janela selecionada; amplitude indica a parcela de ações positivas, e concentração mede quanto os dois maiores ganhos representam dos ganhos positivos.")

    st.markdown("### Destaques por ativo")
    filter_cols = st.columns(2)
    classes = ["Todas as classes"] + sorted({row["class"] for row in asset_rows})
    sectors = ["Todos os setores"] + sorted({row["sector"] for row in asset_rows})
    selected_class = filter_cols[0].selectbox("Classe", classes, key="terminal_b3_class")
    selected_sector = filter_cols[1].selectbox("Setor / tema", sectors, key="terminal_b3_sector")
    filtered = [row for row in asset_rows if (selected_class == "Todas as classes" or row["class"] == selected_class) and (selected_sector == "Todos os setores" or row["sector"] == selected_sector)]

    def render_b3_rank(period: str, label: str):
        valid = [row for row in filtered if row.get(period) is not None]
        if not valid:
            st.info(f"Sem histórico suficiente para o ranking de {label.lower()} nesta seleção.")
            return
        leaders = sorted(valid, key=lambda row: row[period], reverse=True)[:5]
        laggards = sorted(valid, key=lambda row: row[period])[:5]
        left, right = st.columns(2)
        for col, heading, rows in ((left, f"Maiores altas · {label}", leaders), (right, f"Maiores quedas · {label}", laggards)):
            with col:
                st.markdown(f"**{heading}**")
                table = pd.DataFrame([{"Ativo": r["symbol"], "Nome": r["name"], "Classe": r["class"], "Setor": r["sector"], "Variação": f"{r[period]:+.2f}%", "vs BOVA11": f"{r['relative_5d' if period == 'return_5d' else 'relative_21d']:+.2f} p.p." if r["relative_5d" if period == "return_5d" else "relative_21d"] is not None else "—", "Tendência 20/50": r["trend"], "Volume na última sessão": r["volume_signal"], "Vol. / mediana 20d": f"{r['volume_ratio']:.2f}x" if r["volume_ratio"] is not None else "—"} for r in rows])
                st.dataframe(table, hide_index=True, use_container_width=True, column_config={
                    "Variação": st.column_config.TextColumn(),
                    "vs BOVA11": st.column_config.TextColumn(),
                    "Tendência 20/50": st.column_config.TextColumn(),
                    "Volume na última sessão": st.column_config.TextColumn(),
                    "Vol. / mediana 20d": st.column_config.TextColumn(),
                })

    render_b3_rank("return_5d", "5 pregões")
    render_b3_rank("return_21d", "21 pregões")
    st.caption("Leitura quantitativa descritiva, não recomendação. Força relativa = retorno do ativo menos retorno do BOVA11. Regime setorial compara o sinal das médias de 5 e 21 pregões. Concentração top 2 = parcela dos ganhos positivos atribuída às duas maiores altas da amostra. Tendência exige preço e médias de 20/50 alinhados; confirmação de volume exige volume diário ≥1,5x a mediana anterior e retorno positivo/negativo na última sessão.")


@st.cache_data(ttl=900, show_spinner=False)
def get_watchlist_payload_cached(global_data, schema_version="watchlist_v4_position_only"):
    from execution.watchlist_ai import generate_watchlist

    return generate_watchlist(global_data)


@st.cache_data(ttl=1800, show_spinner=False)
def get_watchlist_chart_candles(ticker: str, period: str = "6mo", interval: str = "1h"):
    if not ticker:
        return []
    try:
        import yfinance as yf

        df = yf.download(
            ticker,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=10,
        )
        if df is None or df.empty:
            return []
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        df = df.resample("4h").agg({
            "Open": "first",
            "High": "max",
            "Low": "min",
            "Close": "last",
        }).dropna(subset=["Open", "High", "Low", "Close"]).tail(180)
        candles = []
        for ts, row in df.iterrows():
            candles.append({
                "time": int(pd.Timestamp(ts).timestamp()),
                "open": float(row["Open"]),
                "high": float(row["High"]),
                "low": float(row["Low"]),
                "close": float(row["Close"]),
            })
        return candles
    except Exception:
        return []


def _watchlist_activation_info(item: dict, candles: list[dict]) -> dict:
    try:
        entry_price = float(item.get("entrada") or item.get("entrada_ideal"))
        for candle in reversed(candles or []):
            if float(candle["low"]) <= entry_price <= float(candle["high"]):
                timestamp = int(candle["time"])
                dt_br = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ZoneInfo("America/Sao_Paulo"))
                return {
                    "price": entry_price,
                    "time": timestamp,
                    "label": dt_br.strftime("%d/%m/%Y %H:%M"),
                }
    except Exception:
        pass
    return {"price": None, "time": None, "label": "Aguardando entrada"}


def _watchlist_chart_html(item: dict, uid: str) -> str:
    ticker = str(item.get("ticker") or "").strip()
    candles = get_watchlist_chart_candles(ticker)
    if not candles:
        return "<div class='wl-chart-empty'>Grafico indisponivel para este ativo.</div>"

    def level(label, key, color, style=0):
        value = item.get(key)
        try:
            value = float(value)
            if value <= 0:
                return None
            return {"label": label, "price": value, "color": color, "style": style}
        except Exception:
            return None

    levels = [
        level("Atual", "preco_atual", "#F8FAFC", 2),
        level("Entrada", "entrada", "#22D3EE", 0),
        level("Gain parcial", "gain_1", "#00FFA3", 0),
        level("Gain final", "gain_final", "#10B981", 0),
        level("Loss", "loss", "#FF4B4B", 0),
    ]
    activation = _watchlist_activation_info(item, candles)
    payload = json.dumps({
        "candles": candles,
        "levels": [item for item in levels if item],
        "entryPrice": activation.get("price"),
        "activationTime": activation.get("time"),
    }, ensure_ascii=False)
    return f"""
    <div id="wl-chart-{uid}" class="wl-chart"></div>
    <script>
    (function() {{
      const payload = {payload};
      const root = document.getElementById("wl-chart-{uid}");
      if (!root || !window.LightweightCharts || !payload.candles || !payload.candles.length) return;
      const chart = LightweightCharts.createChart(root, {{
        layout: {{ background: {{ color: "#020617" }}, textColor: "#CBD5E1" }},
        grid: {{ vertLines: {{ color: "rgba(148,163,184,.10)" }}, horzLines: {{ color: "rgba(148,163,184,.10)" }} }},
        rightPriceScale: {{ borderColor: "rgba(148,163,184,.20)" }},
        timeScale: {{ borderColor: "rgba(148,163,184,.20)", timeVisible: false, rightOffset: 5, barSpacing: 5 }},
        crosshair: {{ mode: 1 }},
        handleScroll: false,
        handleScale: true,
      }});
      let series;
      if (chart.addSeries && LightweightCharts.CandlestickSeries) {{
        series = chart.addSeries(LightweightCharts.CandlestickSeries, {{
          upColor: "#00C896", downColor: "#FF4B4B", borderVisible: false,
          wickUpColor: "#00C896", wickDownColor: "#FF4B4B"
        }});
      }} else {{
        series = chart.addCandlestickSeries({{
          upColor: "#00C896", downColor: "#FF4B4B", borderVisible: false,
          wickUpColor: "#00C896", wickDownColor: "#FF4B4B"
        }});
      }}
      series.setData(payload.candles);
      if (payload.activationTime && series.setMarkers) {{
        series.setMarkers([{{
          time: payload.activationTime,
          position: "aboveBar",
          color: "#22D3EE",
          shape: "circle",
          text: "ENTRADA"
        }}]);
      }}
      (payload.levels || []).forEach(function(level) {{
        series.createPriceLine({{
          price: level.price,
          color: level.color,
          lineWidth: 2,
          lineStyle: level.style || 0,
          axisLabelVisible: true,
          title: level.label,
        }});
      }});
      chart.timeScale().fitContent();
      new ResizeObserver(function() {{
        chart.applyOptions({{ width: root.clientWidth }});
      }}).observe(root);
    }})();
    </script>
    """


def pagina_watchlist():
    """Radar IA TTS Position Trade."""
    st.title("WATCHLIST")
    st.caption("Radar IA TTS para Position Trade: Brasil, EUA, Cripto, Moedas, Commodities e Metais.")

    global_data = get_global_markets_data()
    if st.button("Atualizar Watchlist agora", type="primary", use_container_width=True, key="watchlist_refresh_now"):
        get_watchlist_payload_cached.clear()

    try:
        payload = get_watchlist_payload_cached(global_data, "watchlist_v4_position_only")
    except Exception as e:
        st.error(f"Nao foi possivel gerar a WATCHLIST agora: {e}")
        return

    raw_recs = [rec for rec in payload.get("recommendations", []) if rec.get("tipo") == "Position"]
    macro = payload.get("macro", {})
    quality = payload.get("data_quality", {})

    def fmt_price(value):
        if value is None or value == "":
            return "---"
        try:
            return f"{float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        except Exception:
            return str(value)

    def as_float(value):
        try:
            if value is None or value == "":
                return None
            return float(value)
        except Exception:
            return None

    def fmt_pct(value):
        if value is None:
            return "---"
        try:
            sign = "+" if float(value) > 0 else ""
            return f"{sign}{float(value):.2f}%".replace(".", ",")
        except Exception:
            return "---"

    def pct_from_base(target, base):
        target_f = as_float(target)
        base_f = as_float(base)
        if target_f is None or base_f is None or base_f == 0:
            return None
        return ((target_f / base_f) - 1) * 100

    def trade_pct(target, base, direction="compra"):
        target_f = as_float(target)
        base_f = as_float(base)
        if target_f is None or base_f is None or base_f == 0 or target_f == 0:
            return None
        if str(direction).lower() == "venda":
            return ((base_f / target_f) - 1) * 100
        return ((target_f / base_f) - 1) * 100

    def pct_class(value, neutral_band=0.05):
        if value is None:
            return "neutral"
        if value > neutral_band:
            return "positive"
        if value < -neutral_band:
            return "negative"
        return "flat"

    def enrich_watchlist_recommendation(item):
        enriched = dict(item)
        activation = _watchlist_activation_info(
            item,
            get_watchlist_chart_candles(str(item.get("ticker") or "").strip()),
        )
        enriched["entrada_ativada"] = bool(activation.get("time"))
        enriched["entrada_ativada_em"] = activation.get("label")
        enriched["entrada_ativada_ts"] = activation.get("time")
        return enriched

    recs = [enrich_watchlist_recommendation(rec) for rec in raw_recs]

    def score_color(score):
        try:
            score = float(score)
        except Exception:
            score = 0
        if score >= 72:
            return "#00FFA3"
        if score >= 62:
            return "#FFB020"
        if score >= 52:
            return "#94A3B8"
        return "#FF4B4B"

    st.markdown(
        f"""
        <style>
          .wl-kpi-grid {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin:10px 0 16px;}}
          .wl-panel-grid {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px;}}
          .wl-kpi {{background:#0B1220; border:1px solid #1F2937; border-radius:8px; padding:12px;}}
          .wl-kpi span {{display:block; color:#94A3B8; font-size:.72rem; font-weight:800; text-transform:uppercase;}}
          .wl-kpi strong {{display:block; color:#F8FAFC; font-size:1.1rem; margin-top:5px;}}
          .wl-category {{--cat:#38BDF8; --cat-rgb:56,189,248; border:1px solid rgba(var(--cat-rgb),.42); border-top:3px solid var(--cat); border-radius:10px; background:linear-gradient(180deg,rgba(var(--cat-rgb),.13),rgba(11,18,32,.48) 24%,rgba(11,18,32,.12)); padding:14px; margin:0 0 18px; box-shadow:0 12px 32px rgba(0,0,0,.18);}}
          .wl-category-header {{display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:10px;}}
          .wl-category-name {{display:flex; align-items:center; gap:8px; color:#F8FAFC; font-size:1rem; font-weight:950; letter-spacing:.02em; text-transform:uppercase;}}
          .wl-category-dot {{width:9px; height:9px; border-radius:999px; background:var(--cat); box-shadow:0 0 16px rgba(var(--cat-rgb),.82); flex:0 0 auto;}}
          .wl-category-subtitle {{color:var(--cat); font-size:.7rem; font-weight:950; text-transform:uppercase; text-align:right;}}
          .wl-card {{border:1px solid #263244; border-radius:8px; background:#0B1220; padding:13px 14px; margin-bottom:10px; position:relative;}}
          .wl-card.selected {{border-color:rgba(0,255,163,.72); border-left:5px solid #00FFA3; background:linear-gradient(90deg, rgba(0,255,163,.10), #0B1220 38%); box-shadow:0 0 0 1px rgba(0,255,163,.10), 0 10px 28px rgba(0,0,0,.24);}}
          .wl-card.selected.short {{border-color:rgba(255,75,75,.72); border-left-color:#FF4B4B; background:linear-gradient(90deg, rgba(255,75,75,.12), #0B1220 38%);}}
          .wl-head {{display:flex; justify-content:space-between; gap:12px; align-items:flex-start;}}
          .wl-symbol {{font-size:1.05rem; color:#FFF; font-weight:950;}}
          .wl-direction {{display:inline-block; margin-left:6px; border-radius:999px; padding:2px 7px; font-size:.66rem; font-weight:950; vertical-align:middle;}}
          .wl-direction.compra {{color:#00FFA3; border:1px solid rgba(0,255,163,.52); background:rgba(0,255,163,.08);}}
          .wl-direction.venda {{color:#FFB4A8; border:1px solid rgba(255,75,75,.55); background:rgba(255,75,75,.10);}}
          .wl-meta {{color:#94A3B8; font-size:.76rem; margin-top:3px;}}
          .wl-selected-badge {{display:inline-block; margin-left:8px; border:1px solid rgba(0,255,163,.55); border-radius:999px; padding:2px 7px; color:#00FFA3; background:rgba(0,255,163,.08); font-size:.66rem; font-weight:950; vertical-align:middle;}}
          .wl-score {{font-size:1.35rem; font-weight:950; text-align:right;}}
          .wl-grid {{display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:8px; margin-top:12px;}}
          .wl-box {{background:#111827; border:1px solid #1F2937; border-radius:7px; padding:8px; min-height:58px;}}
          .wl-box span {{color:#94A3B8; font-size:.68rem; display:block;}}
          .wl-box b {{color:#F8FAFC; font-size:.88rem; display:block; margin-top:3px;}}
          .wl-box small {{display:block; color:#64748B; font-size:.64rem; margin-top:2px; line-height:1.2;}}
          .wl-box.price {{border-color:#334155; background:linear-gradient(180deg,#111827,#0B1220);}}
          .wl-box.entry {{border-color:rgba(56,189,248,.40); background:rgba(14,116,144,.12);}}
          .wl-box.gain {{border-color:rgba(0,255,163,.36); background:rgba(0,255,163,.08);}}
          .wl-box.loss {{border-color:rgba(255,75,75,.38); background:rgba(255,75,75,.08);}}
          .wl-box.result.positive {{border-color:rgba(0,255,163,.62); background:linear-gradient(180deg,rgba(0,255,163,.16),rgba(0,255,163,.06));}}
          .wl-box.result.negative {{border-color:rgba(255,75,75,.62); background:linear-gradient(180deg,rgba(255,75,75,.16),rgba(255,75,75,.06));}}
          .wl-box.result.flat {{border-color:rgba(255,176,32,.58); background:linear-gradient(180deg,rgba(255,176,32,.14),rgba(255,176,32,.05));}}
          .wl-box.result.neutral {{border-color:#334155;}}
          .wl-pct-positive {{color:#00FFA3 !important;}}
          .wl-pct-negative {{color:#FF4B4B !important;}}
          .wl-pct-flat {{color:#FFB020 !important;}}
          .wl-pct-neutral {{color:#94A3B8 !important;}}
          .wl-text {{color:#CBD5E1; font-size:.86rem; line-height:1.45; margin-top:10px;}}
          .wl-action {{display:inline-block; border:1px solid #334155; border-radius:999px; padding:4px 8px; font-size:.72rem; font-weight:900; color:#F8FAFC; background:#111827; margin-top:8px;}}
          .wl-chart {{height:230px; width:100%; margin-top:12px; border:1px solid rgba(148,163,184,.18); border-radius:8px; background:#020617; overflow:hidden;}}
          .wl-chart-empty {{margin-top:12px; border:1px solid rgba(148,163,184,.18); border-radius:8px; background:#020617; color:#94A3B8; padding:14px; font-size:.78rem; font-weight:800;}}
          .wl-panel-title {{display:flex; justify-content:space-between; align-items:center; gap:10px; margin:4px 0 10px;}}
          .wl-panel-title h3 {{margin:0; color:#F8FAFC; font-size:1.05rem;}}
          .wl-panel-title span {{color:#94A3B8; font-size:.72rem; font-weight:800; text-transform:uppercase;}}
          .wl-comment {{border:1px solid rgba(var(--cat-rgb),.34); background:rgba(9,15,26,.68); border-radius:8px; padding:11px 12px; color:#CBD5E1; font-size:.86rem; line-height:1.45; margin-bottom:10px;}}
          .wl-empty {{border:1px solid rgba(var(--cat-rgb),.26); background:rgba(var(--cat-rgb),.10); color:#BAE6FD; border-radius:8px; padding:13px 14px; font-size:.86rem;}}
          @media(max-width:900px) {{.wl-kpi-grid {{grid-template-columns:1fr 1fr;}} .wl-panel-grid {{grid-template-columns:1fr;}} .wl-grid {{grid-template-columns:1fr 1fr;}}}}
        </style>
        <div class="wl-kpi-grid">
          <div class="wl-kpi"><span>Regime Macro</span><strong>{html.escape(str(macro.get('regime', '---')))}</strong></div>
          <div class="wl-kpi"><span>Score Macro</span><strong>{html.escape(str(macro.get('score', '---')))}</strong></div>
          <div class="wl-kpi"><span>Ativos carregados</span><strong>{quality.get('assets_loaded', 0)}</strong><small style="color:#94A3B8;">Hist {quality.get('historical_assets', 0)} | Dash {quality.get('dashboard_assets', 0)}</small></div>
          <div class="wl-kpi"><span>Atualizado</span><strong>{html.escape(str(payload.get('generated_at', '---'))[11:])}</strong></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    wl_component_css = """
    <style>
      body {margin:0; background:transparent; font-family:"Inter","Segoe UI",Arial,sans-serif; color:#F8FAFC;}
      .wl-category {--cat:#38BDF8; --cat-rgb:56,189,248; border:1px solid rgba(var(--cat-rgb),.42); border-top:3px solid var(--cat); border-radius:10px; background:linear-gradient(180deg,rgba(var(--cat-rgb),.13),rgba(11,18,32,.48) 24%,rgba(11,18,32,.12)); padding:14px; margin:0 0 18px; box-shadow:0 12px 32px rgba(0,0,0,.18);}
      .wl-category-header {display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:10px;}
      .wl-category-name {display:flex; align-items:center; gap:8px; color:#F8FAFC; font-size:1rem; font-weight:950; letter-spacing:.02em; text-transform:uppercase;}
      .wl-category-dot {width:9px; height:9px; border-radius:999px; background:var(--cat); box-shadow:0 0 16px rgba(var(--cat-rgb),.82); flex:0 0 auto;}
      .wl-category-subtitle {color:var(--cat); font-size:.7rem; font-weight:950; text-transform:uppercase; text-align:right;}
      .wl-comment {border:1px solid rgba(var(--cat-rgb),.34); background:rgba(9,15,26,.68); border-radius:8px; padding:11px 12px; color:#CBD5E1; font-size:.86rem; line-height:1.45; margin-bottom:10px;}
      .wl-card {border:1px solid #263244; border-radius:8px; background:#0B1220; padding:13px 14px; margin-bottom:10px; position:relative;}
      .wl-card.selected {border-color:rgba(0,255,163,.72); border-left:5px solid #00FFA3; background:linear-gradient(90deg, rgba(0,255,163,.10), #0B1220 38%); box-shadow:0 0 0 1px rgba(0,255,163,.10), 0 10px 28px rgba(0,0,0,.24);}
      .wl-card.selected.short {border-color:rgba(255,75,75,.72); border-left-color:#FF4B4B; background:linear-gradient(90deg, rgba(255,75,75,.12), #0B1220 38%);}
      .wl-head {display:flex; justify-content:space-between; gap:12px; align-items:flex-start;}
      .wl-symbol {font-size:1.05rem; color:#FFF; font-weight:950;}
      .wl-direction {display:inline-block; margin-left:6px; border-radius:999px; padding:2px 7px; font-size:.66rem; font-weight:950; vertical-align:middle;}
      .wl-direction.compra {color:#00FFA3; border:1px solid rgba(0,255,163,.52); background:rgba(0,255,163,.08);}
      .wl-direction.venda {color:#FFB4A8; border:1px solid rgba(255,75,75,.55); background:rgba(255,75,75,.10);}
      .wl-meta {color:#94A3B8; font-size:.76rem; margin-top:3px;}
      .wl-selected-badge {display:inline-block; margin-left:8px; border:1px solid rgba(0,255,163,.55); border-radius:999px; padding:2px 7px; color:#00FFA3; background:rgba(0,255,163,.08); font-size:.66rem; font-weight:950; vertical-align:middle;}
      .wl-score {font-size:1.35rem; font-weight:950; text-align:right;}
      .wl-grid {display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:8px; margin-top:12px;}
      .wl-box {background:#111827; border:1px solid #1F2937; border-radius:7px; padding:8px; min-height:58px;}
      .wl-box span {color:#94A3B8; font-size:.68rem; display:block;}
      .wl-box b {color:#F8FAFC; font-size:.88rem; display:block; margin-top:3px;}
      .wl-box small {display:block; color:#64748B; font-size:.64rem; margin-top:2px; line-height:1.2;}
      .wl-box.price {border-color:#334155; background:linear-gradient(180deg,#111827,#0B1220);}
      .wl-box.entry {border-color:rgba(56,189,248,.40); background:rgba(14,116,144,.12);}
      .wl-box.gain {border-color:rgba(0,255,163,.36); background:rgba(0,255,163,.08);}
      .wl-box.loss {border-color:rgba(255,75,75,.38); background:rgba(255,75,75,.08);}
      .wl-box.result.positive {border-color:rgba(0,255,163,.62); background:linear-gradient(180deg,rgba(0,255,163,.16),rgba(0,255,163,.06));}
      .wl-box.result.negative {border-color:rgba(255,75,75,.62); background:linear-gradient(180deg,rgba(255,75,75,.16),rgba(255,75,75,.06));}
      .wl-box.result.flat {border-color:rgba(255,176,32,.58); background:linear-gradient(180deg,rgba(255,176,32,.14),rgba(255,176,32,.05));}
      .wl-pct-positive {color:#00FFA3 !important;} .wl-pct-negative {color:#FF4B4B !important;} .wl-pct-flat {color:#FFB020 !important;} .wl-pct-neutral {color:#94A3B8 !important;}
      .wl-text {color:#CBD5E1; font-size:.86rem; line-height:1.45; margin-top:10px;}
      .wl-action {display:inline-block; border:1px solid #334155; border-radius:999px; padding:4px 8px; font-size:.72rem; font-weight:900; color:#F8FAFC; background:#111827; margin-top:8px;}
      .wl-chart {height:230px; width:100%; margin-top:12px; border:1px solid rgba(148,163,184,.18); border-radius:8px; background:#020617; overflow:hidden;}
      .wl-chart-empty {margin-top:12px; border:1px solid rgba(148,163,184,.18); border-radius:8px; background:#020617; color:#94A3B8; padding:14px; font-size:.78rem; font-weight:800;}
      .wl-empty {border:1px solid rgba(var(--cat-rgb),.26); background:rgba(var(--cat-rgb),.10); color:#BAE6FD; border-radius:8px; padding:13px 14px; font-size:.86rem;}
      @media(max-width:900px){.wl-grid{grid-template-columns:1fr 1fr;}}
    </style>
    """

    def build_recommendation_cards(items, limit=10, uid_prefix="wl"):
        if not items:
            return '<div class="wl-empty">Sem recomendacoes com dados suficientes para este bloco.</div>'
        html_cards = []
        for idx, item in enumerate(sorted(items, key=lambda r: r.get("score_atual", 0), reverse=True)[:limit]):
            score = item.get("score_atual", 0)
            color = score_color(score)
            action_text = str(item.get("acao", "---"))
            direction = str(item.get("direcao", "compra")).lower()
            direction = "venda" if direction == "venda" else "compra"
            direction_label = "SHORT" if direction == "venda" else "LONG"
            selected = action_text in {"comprar", "vender"} or float(score or 0) >= 72
            card_class = "wl-card selected short" if selected and direction == "venda" else "wl-card selected" if selected else "wl-card"
            selected_badge = '<span class="wl-selected-badge">SELECIONADA</span>' if selected else ""
            ref_entry = item.get("entrada") or item.get("entrada_ideal")
            is_active = bool(item.get("entrada_ativada"))
            result_pct = trade_pct(item.get("preco_atual"), ref_entry, direction) if is_active else None
            result_class = pct_class(result_pct)
            result_text = fmt_pct(result_pct) if is_active else "Aguardando"
            result_hint = "pos entrada" if is_active else "sem ativacao"
            gain_1_pct = trade_pct(item.get("gain_1"), ref_entry, direction)
            gain_final_pct = trade_pct(item.get("gain_final"), ref_entry, direction)
            loss_pct = trade_pct(item.get("loss"), ref_entry, direction)
            activation_label = item.get("entrada_ativada_em") or "Aguardando entrada"
            chart_html = _watchlist_chart_html(item, f"{uid_prefix}-{idx}")
            html_cards.append(
                f"""
                <div class="{card_class}">
                  <div class="wl-head">
                    <div>
                      <div class="wl-symbol">{html.escape(str(item.get('ativo', '---')))} <span class="wl-direction {direction}">{direction_label}</span> <span style="color:#94A3B8;font-size:.78rem;">{html.escape(str(item.get('tipo', '---')))}</span>{selected_badge}</div>
                      <div class="wl-meta">{html.escape(str(item.get('bloco', '---')))} | {html.escape(str(item.get('setor', '---')))} | {html.escape(str(item.get('status', '---')))}</div>
                    </div>
                    <div>
                      <div class="wl-score" style="color:{color};">{score}</div>
                      <div style="color:#94A3B8;font-size:.7rem;text-align:right;">score atual</div>
                    </div>
                  </div>
                  <div class="wl-grid">
                    <div class="wl-box price"><span>Preco atual</span><b>{fmt_price(item.get('preco_atual'))}</b><small>referencia viva</small></div>
                    <div class="wl-box result {result_class}"><span>Resultado</span><b class="wl-pct-{result_class}">{html.escape(str(result_text))}</b><small>{result_hint}</small></div>
                    <div class="wl-box entry"><span>Entrada</span><b>{fmt_price(ref_entry)}</b><small>preco unico</small></div>
                    <div class="wl-box gain"><span>Gain parcial</span><b>{fmt_price(item.get('gain_1'))}</b><small>{fmt_pct(gain_1_pct)}</small></div>
                    <div class="wl-box gain"><span>Gain final</span><b>{fmt_price(item.get('gain_final'))}</b><small>{fmt_pct(gain_final_pct)}</small></div>
                    <div class="wl-box loss"><span>Loss</span><b>{fmt_price(item.get('loss'))}</b><small>{fmt_pct(loss_pct)}</small></div>
                  </div>
                  <div class="wl-text"><b>Ativacao:</b> {html.escape(str(activation_label))}</div>
                  <div class="wl-text"><b>Tese:</b> {html.escape(str(item.get('tese_principal', '')))}</div>
                  <div class="wl-text"><b>Confirmacoes:</b> {html.escape(str(item.get('confirmacoes', '')))}</div>
                  <div class="wl-text"><b>Filtros:</b> {html.escape(str(item.get('filtros', '---')))}</div>
                  <span class="wl-action">{html.escape(str(item.get('acao', '---')).upper())} | RR {html.escape(str(item.get('risco_retorno', '---')))} | {html.escape(str(item.get('tamanho_sugerido', '---')))} | {html.escape(str(item.get('fonte_descricao', 'historico yfinance')))}</span>
                  {chart_html}
                </div>
                """
            )
        return "".join(line.strip() for line in "".join(html_cards).splitlines())

    def render_recommendations(items, limit=10, uid_prefix="wl-detail"):
        selected_items = sorted(items, key=lambda r: r.get("score_atual", 0), reverse=True)[:limit]
        html_cards = (
            '<script src="https://unpkg.com/lightweight-charts/dist/lightweight-charts.standalone.production.js"></script>'
            + wl_component_css
            + build_recommendation_cards(selected_items, limit, uid_prefix)
        )
        components.html(html_cards, height=max(150, len(selected_items) * 485 + 40), scrolling=True)

    def rec_filter(tipo=None, bloco=None):
        out = recs
        if tipo:
            out = [r for r in out if r.get("tipo") == tipo]
        if bloco:
            out = [r for r in out if str(r.get("bloco", "")).startswith(bloco)]
        return out

    def render_watchlist_results(rows):
        st.markdown("#### Registro de takes e stops")
        if not rows:
            st.caption("Ainda nao houve recomendacao com take ou stop atingido.")
            return
        df_results = pd.DataFrame(rows).tail(30).iloc[::-1].copy()
        cols = ["data", "ativo", "direcao", "tipo", "bloco", "evento", "entrada", "saida", "preco_atual", "resultado_pct", "score"]
        df_results = df_results[[c for c in cols if c in df_results.columns]]
        rename = {
            "data": "Data",
            "ativo": "Ativo",
            "direcao": "Direcao",
            "tipo": "Tipo",
            "bloco": "Bloco",
            "evento": "Evento",
            "entrada": "Entrada",
            "saida": "Saida",
            "preco_atual": "Preco atual",
            "resultado_pct": "Resultado %",
            "score": "Score",
        }
        df_results = df_results.rename(columns=rename)
        if "Resultado %" in df_results.columns:
            df_results["Resultado %"] = pd.to_numeric(df_results["Resultado %"], errors="coerce")

        def style_result(row):
            result = row.get("Resultado %", 0)
            event = str(row.get("Evento", ""))
            color = "color:#00FFA3; font-weight:900;" if result >= 0 else "color:#FF4B4B; font-weight:900;"
            bg = "background-color:rgba(0,255,163,.08);" if "TAKE" in event else "background-color:rgba(255,75,75,.08);"
            return [bg + (color if col == "Resultado %" else "") for col in row.index]

        styled = (
            df_results.style
            .apply(style_result, axis=1)
            .format({
                "Entrada": "{:,.2f}",
                "Saida": "{:,.2f}",
                "Preco atual": "{:,.2f}",
                "Resultado %": "{:+.2f}%",
            }, na_rep="---")
        )
        st.dataframe(styled, hide_index=True, use_container_width=True, height=min(430, 38 + len(df_results) * 35))

    comments = payload.get("commentary", {})
    watchlist_blocks = [
        ("Brasil", "Brasil - Acoes", "Position Trade", "brasil", 5, "#00FFA3", "0,255,163"),
        ("EUA", "EUA - ETFs Setoriais", "Rotacao setorial", "eua", 5, "#38BDF8", "56,189,248"),
        ("Cripto", "Cripto", "Liquidez + beta", "cripto", 4, "#F59E0B", "245,158,11"),
        ("Moedas", "Moedas / Forex", "FX macro", "moedas", 4, "#22D3EE", "34,211,238"),
        ("Commodities", "Commodities", "Energia + graos", "commodities", 4, "#F97316", "249,115,22"),
        ("Metais", "Metais", "Preciosos + industriais", "metais", 4, "#FACC15", "250,204,21"),
    ]

    def block_comment(comment_key, title):
        text = comments.get(comment_key)
        if text:
            return text
        return f"Radar {title} aguardando novo ciclo de dados. Clique em Atualizar Watchlist agora se o cache antigo ainda estiver ativo."

    def render_panel(block_prefix, title, subtitle, comment_key, limit, color, rgb):
        panel_items = rec_filter(bloco=block_prefix)
        cards_html = build_recommendation_cards(panel_items, limit=limit, uid_prefix=f"panel-{block_prefix}")
        panel_html = (
            '<script src="https://unpkg.com/lightweight-charts/dist/lightweight-charts.standalone.production.js"></script>'
            + wl_component_css
            + f'<div class="wl-category" style="--cat:{html.escape(color)}; --cat-rgb:{html.escape(rgb)};">'
            f'<div class="wl-category-header">'
            f'<div class="wl-category-name"><span class="wl-category-dot"></span>{html.escape(title)}</div>'
            f'<div class="wl-category-subtitle">{html.escape(subtitle)}</div>'
            f'</div>'
            f'<div class="wl-comment">{html.escape(str(block_comment(comment_key, title)))}</div>'
            f'{cards_html}'
            f'</div>'
        )
        panel_count = min(len(panel_items), limit)
        components.html(panel_html, height=max(210, panel_count * 515 + 95), scrolling=True)

    st.markdown("#### Mesa WATCHLIST")
    for idx in range(0, len(watchlist_blocks), 2):
        left, right = st.columns(2, gap="large")
        with left:
            render_panel(*watchlist_blocks[idx])
        if idx + 1 < len(watchlist_blocks):
            with right:
                render_panel(*watchlist_blocks[idx + 1])

    st.markdown("---")
    try:
        from execution.watchlist_ai import update_watchlist_results

        watchlist_results = update_watchlist_results(recs)
    except Exception as e:
        watchlist_results = []
        st.caption(f"Registro de takes/stops indisponivel agora: {e}")
    render_watchlist_results(watchlist_results)

    st.markdown("---")

    tabs = st.tabs([
        "Visao Macro Global",
        "Brasil - Acoes",
        "EUA - Rotacao Setorial",
        "Cripto",
        "Moedas",
        "Commodities",
        "Metais",
        "Position",
        "Comentario da IA",
    ])

    with tabs[0]:
        st.markdown("#### Visao Macro Global")
        st.write(f"Regime: **{macro.get('regime', '---')}** | SPX: `{macro.get('spx')}` | Nasdaq: `{macro.get('nasdaq')}` | VIX: `{macro.get('vix')}` | DXY: `{macro.get('dxy')}` | US02Y: `{macro.get('us02y')}` | EWZ: `{macro.get('ewz')}` | IBOV: `{macro.get('ibov')}`")
        st.caption(f"Fonte: {quality.get('source', '---')}. Takes e stops acionados ficam registrados no historico local da WATCHLIST.")
    with tabs[1]:
        render_recommendations(rec_filter(bloco="Brasil"), limit=16, uid_prefix="tab-brasil")
    with tabs[2]:
        render_recommendations(rec_filter(bloco="EUA"), limit=10, uid_prefix="tab-eua")
    with tabs[3]:
        render_recommendations(rec_filter(bloco="Cripto"), limit=10, uid_prefix="tab-cripto")
    with tabs[4]:
        render_recommendations(rec_filter(bloco="Moedas"), limit=10, uid_prefix="tab-moedas")
    with tabs[5]:
        render_recommendations(rec_filter(bloco="Commodities"), limit=10, uid_prefix="tab-commodities")
    with tabs[6]:
        render_recommendations(rec_filter(bloco="Metais"), limit=10, uid_prefix="tab-metais")
    with tabs[7]:
        st.markdown("#### Radar Position")
        for block_prefix, title, *_rest in watchlist_blocks:
            st.markdown(f"##### {title}")
            render_recommendations(rec_filter(tipo="Position", bloco=block_prefix), limit=6, uid_prefix=f"tab-position-{block_prefix}")
    with tabs[8]:
        for _block_prefix, title, _subtitle, comment_key, _limit, _color, _rgb in watchlist_blocks:
            st.markdown(f"#### {title}\n{block_comment(comment_key, title)}")


@st.cache_data(ttl=1800, show_spinner=False)
def get_watchlist_quant_history_cached(tickers: tuple[str, ...], schema_version="watchlist_quant_history_v1"):
    from execution.watchlist_quant import _download_history

    return _download_history(list(tickers))


@st.cache_data(ttl=15, show_spinner=False)
def get_watchlist_quant_cached(global_data, schema_version="watchlist_quant_v4"):
    from execution.watchlist_quant import RETURN_ANOMALY_ASSETS, _asset_universe, build_watchlist_quant

    tickers = tuple(item["ticker"] for item in _asset_universe()) + tuple(
        item["ticker"] for item in RETURN_ANOMALY_ASSETS
    )
    history_frames = get_watchlist_quant_history_cached(tickers)
    return build_watchlist_quant(global_data, history_frames=history_frames)


@st.fragment(run_every="15s")
def pagina_watchlist_quant():
    """Quant screening using dashboard/watchlist universe."""
    heading, actions = st.columns([5, 1])
    with heading:
        st.title("WATCHLIST QUANT")
        st.caption("Screening quantitativo multiativos · tendência, desvios, pares e volatilidade")

    global_data = get_global_markets_data()
    with actions:
        if st.button("Atualizar", icon=":material/refresh:", use_container_width=True, key="watchlist_quant_refresh"):
            get_watchlist_quant_cached.clear()

    try:
        payload = get_watchlist_quant_cached(global_data, "watchlist_quant_v9")
    except Exception as e:
        st.error(f"Nao foi possivel gerar o screening quant agora: {e}")
        return

    overview = st.columns(4)
    overview_items = [
        ("Ativos analisados", payload.get("assets_loaded", 0), "Com histórico diário suficiente para triagem"),
        ("Preço WebSocket", payload.get("screen_realtime_assets", 0), "Tick atual com idade máxima de 20s"),
        ("Preço diário", payload.get("screen_daily_assets", 0), "Sem tick fresco: último fechamento disponível"),
        ("Atualização", payload.get("generated_at", "—"), "Horário de geração do screening"),
    ]
    for column, (label, value, help_text) in zip(overview, overview_items):
        with column.container(border=True):
            st.metric(label, value)
            st.caption(help_text)

    with st.container(border=True):
        st.markdown("**Como ler o resultado**")
        st.write(
            "Cada aba separa o que foi observado do que ainda precisa de confirmação. "
            "Os indicadores históricos usam candles diários do Yahoo; quando disponível, o preço atual é atualizado por WebSocket. "
            "O painel não envia ordens nem transforma um desvio em recomendação automática."
        )

    def render_result(headline: str, detail: str, kind: str = "info"):
        with st.container(border=True):
            st.caption("RESULTADO DO SCREENING")
            getattr(st, kind)(headline)
            st.write(detail)

    def fmt_quant_df(
        rows: list[dict[str, Any]],
        cols: list[str],
        rename: dict[str, str],
        empty_message: str = "Nenhuma leitura atende aos critérios desta categoria agora.",
    ):
        if not rows:
            with st.container(border=True):
                st.info(empty_message)
            return
        prepared = []
        for row in rows:
            item = dict(row)
            if item.get("direction") == "LONG spread":
                item["direction"] = "Long spread"
            elif item.get("direction") == "SHORT spread":
                item["direction"] = "Short spread"
            elif item.get("direction") == "Neutro":
                item["direction"] = "Sem distorção"
            if item.get("regime") == "Compressao":
                item["regime"] = "Compressão"
            elif item.get("regime") == "Expansao":
                item["regime"] = "Expansão"
            age = item.get("quote_age_seconds")
            if item.get("is_realtime"):
                item["quote_freshness"] = f"WS · {float(age):.0f}s" if age is not None else "WS fresco"
                item["data_source"] = item.get("price_source") or "WebSocket"
            elif item.get("price_mode"):
                mode = str(item["price_mode"])
                item["quote_freshness"] = "WebSocket" if "websocket" in mode.casefold() else "Fechamento diário"
                sources = item.get("quote_sources") or {}
                item["data_source"] = " + ".join(str(value) for value in sources.values() if value) or mode
                ages = item.get("quote_ages_seconds") or {}
                age_names = {"a": "Perna A", "b": "Perna B", "spx": "S&P", "nasdaq": "Nasdaq"}
                age_labels = [f"{age_names.get(key, key)} {float(value):.0f}s" for key, value in ages.items() if value is not None]
                if age_labels and "websocket" in mode.casefold():
                    item["quote_freshness"] += " · " + ", ".join(age_labels)
            else:
                item["quote_freshness"] = "Diário"
                item["data_source"] = item.get("price_source") or "Yahoo Finance diário"
            prepared.append(item)
        df = pd.DataFrame(prepared)
        df = df[[col for col in cols if col in df.columns]].rename(columns=rename)
        status_columns = [name for name in ("Estrutura", "Desvio", "Leitura", "Regime") if name in df.columns]
        signed_columns = [name for name in ("Ret. 20d %", "Ret. 60d %", "S&P 500 %", "Nasdaq 100 %") if name in df.columns]

        def status_style(value):
            text = str(value).casefold()
            if "viés de alta" in text or "long spread" in text:
                return "color: #6EE7B7; font-weight: 700; background-color: rgba(16,185,129,.10)"
            if "viés de baixa" in text or "short spread" in text:
                return "color: #FDA4AF; font-weight: 700; background-color: rgba(244,63,94,.10)"
            if "desvio" in text:
                return "color: #FCD34D; font-weight: 700; background-color: rgba(245,158,11,.10)"
            if "expans" in text:
                return "color: #FDBA74; font-weight: 700; background-color: rgba(249,115,22,.10)"
            if "compress" in text:
                return "color: #7DD3FC; font-weight: 700; background-color: rgba(14,165,233,.10)"
            return "color: #CBD5E1"

        def signed_style(value):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return "color: #94A3B8"
            return "color: #6EE7B7" if number > 0 else "color: #FDA4AF" if number < 0 else "color: #CBD5E1"

        styled = df.style
        if status_columns:
            styled = styled.apply(lambda column: column.map(status_style), subset=status_columns)
        if signed_columns:
            styled = styled.apply(lambda column: column.map(signed_style), subset=signed_columns)
        numeric_formats = {
            "Preço atual": "localized", "Ret. 20d %": "%+.2f%%", "Ret. 60d %": "%+.2f%%",
            "MA20": "localized", "MA50": "localized", "Vol. anualizada 20d %": "%.2f%%",
            "Entrada ref.": "localized", "Limite (teto/piso)": "localized", "Stop": "localized", "Alvo": "localized",
            "Z distância MA20": "%+.2f", "Z spread": "%+.2f", "Z divergência": "%+.2f",
            "p-value": "%.4f", "q-value FDR": "%.4f", "Hedge ratio": "%.3f",
            "Meia-vida (dias)": "%.1f", "Vol. anualizada 252d %": "%.2f%%", "Razão 20/252": "%.2fx",
            "Desvio 252d": "%+.2f", "ATR14 %": "%.2f%%",
        }
        column_config = {
            name: st.column_config.NumberColumn(format=format_spec)
            for name, format_spec in numeric_formats.items()
            if name in df.columns
        }
        level_help = {
            "Entrada ref.": "Preço atual usado como referência; WebSocket fresco quando disponível, senão fechamento diário.",
            "Limite (teto/piso)": "0,25 ATR da entrada: teto para viés de alta e piso para viés de baixa.",
            "Stop": "Referência a 1,5 ATR contra o viés.",
            "Alvo": "Referência a 3 ATR a favor do viés, equivalente a 2R frente ao stop de 1,5 ATR.",
        }
        for name, help_text in level_help.items():
            if name in df.columns:
                column_config[name] = st.column_config.NumberColumn(format="localized", help=help_text)
        for name in (
            "Ativo", "Par", "Fonte do preço", "Fontes atuais", "Atualização", "Frescor", "Frescor das pernas",
            "Status dos níveis", "Níveis operacionais", "Alvo / stop", "Níveis em Z",
            "Condição observada", "Por que apareceu", "Interpretação", "Conclusão", "Leitura", "Estado",
        ):
            if name in df.columns:
                column_config[name] = st.column_config.TextColumn(width="medium")
        for name in ("Condição observada", "Por que apareceu", "Interpretação", "Conclusão", "Alvo / stop", "Níveis em Z"):
            if name in df.columns:
                column_config[name] = st.column_config.TextColumn(width="large")
        st.dataframe(
            styled,
            column_config=column_config,
            hide_index=True,
            use_container_width=True,
            height=min(470, 72 + len(df) * 38),
        )

    tab1, tab2, tab3, tab4 = st.tabs(["Tendência", "Desvios", "Pares / Spreads", "Volatilidade"])
    with tab1:
        st.subheader("Tendência e momentum")
        st.caption("Viés definido pelo preço em relação à MA50 e pelo alinhamento entre as médias de 20 e 50 pregões.")
        momentum_rows = payload.get("momentum", [])
        up_count = sum(row.get("direction") == "Viés de alta" for row in momentum_rows)
        down_count = sum(row.get("direction") == "Viés de baixa" for row in momentum_rows)
        mixed_count = len(momentum_rows) - up_count - down_count
        strongest = max(momentum_rows, key=lambda row: abs(float(row.get("ret20") or 0)), default=None)
        strongest_text = (
            f"Maior movimento em 20 pregões: {strongest['symbol']} ({strongest['ret20']:+.2f}%)."
            if strongest else "Ainda não há histórico suficiente para classificar ativos."
        )
        render_result(
            f"{up_count} com viés de alta · {down_count} com viés de baixa · {mixed_count} sem alinhamento",
            strongest_text + " O viés descreve a estrutura observada; não é uma ordem nem um gatilho isolado.",
        )
        st.caption("Níveis de referência calculados pelo ATR14 diário: entrada no preço atual, limite de 0,25 ATR, stop de 1,5 ATR e alvo de 3 ATR (2R). São heurísticos, não validados por backtest; linhas sem viés direcional ficam sem níveis.")
        fmt_quant_df(
            momentum_rows,
            ["symbol", "block", "direction", "price", "entry_price", "entry_limit", "stop", "target", "ret20", "ret60", "quote_freshness", "data_source", "levels_status", "setup"],
            {
                "symbol": "Ativo", "block": "Classe", "direction": "Estrutura", "price": "Preço atual",
                "entry_price": "Entrada ref.", "entry_limit": "Limite (teto/piso)", "stop": "Stop", "target": "Alvo",
                "ret20": "Ret. 20d %", "ret60": "Ret. 60d %", "ma20": "MA20", "ma50": "MA50",
                "vol20": "Vol. anualizada 20d %", "history_observations": "Amostra (pregões)",
                "quote_freshness": "Frescor", "data_source": "Fonte do preço", "levels_status": "Status dos níveis",
                "setup": "Por que apareceu",
            },
            "Sem histórico suficiente para classificar tendência.",
        )
    with tab2:
        st.subheader("Desvios da média")
        st.caption("A distância padronizada da MA20 aponta esticamento relativo. Ela não confirma reversão nem indica direção futura.")
        deviation_rows = payload.get("mean_reversion", [])
        most_stretched = max(deviation_rows, key=lambda row: abs(float(row.get("z20") or 0)), default=None)
        if most_stretched:
            deviation_headline = f"{most_stretched['symbol']} tem o maior afastamento: Z {most_stretched['z20']:+.2f}."
            deviation_detail = f"Leitura: {most_stretched['direction'].lower()}. O filtro lista ativos com |Z| ≥ 1,35; isso mede distância, não uma reversão confirmada."
        else:
            deviation_headline = "Nenhum ativo ultrapassou o limiar de desvio desta tela."
            deviation_detail = "O filtro exige |Z| ≥ 1,35 em relação à MA20; ausência de linha significa que nenhum ativo passou esse corte."
        render_result(deviation_headline, deviation_detail, "warning" if most_stretched else "info")
        fmt_quant_df(
            deviation_rows,
            ["symbol", "block", "direction", "price", "z20", "entry_price", "entry_limit", "stop", "target", "levels_status", "quote_freshness", "data_source", "setup"],
            {
                "symbol": "Ativo", "block": "Classe", "direction": "Desvio", "price": "Preço atual",
                "z20": "Z distância MA20", "entry_price": "Entrada ref.", "entry_limit": "Limite (teto/piso)",
                "stop": "Stop", "target": "Alvo", "levels_status": "Status dos níveis",
                "quote_freshness": "Frescor", "data_source": "Fonte do preço", "setup": "Por que apareceu",
            },
            "Nenhum ativo está fora do corte de desvio |Z| ≥ 1,35 agora.",
        )
    with tab3:
        st.subheader("Pares e spreads")
        pair_trade = payload.get("benchmark_pair_trade", {})
        st.caption(
            "O spread compara os índices após ajuste pelo beta e teste Engle–Granger. A anomalia de retornos da aba Desvios é uma leitura separada."
        )
        if not pair_trade.get("ready"):
            render_result("Pair trade indisponível", pair_trade.get("reason", "Dados insuficientes para avaliar o par."))
        else:
            pair_kpis = st.columns(4)
            pair_kpis[0].metric("Estado", pair_trade["state"])
            pair_kpis[1].metric("Z do spread", f"{pair_trade['zscore']:+.2f}")
            pair_kpis[2].metric("Beta de ajuste", f"{pair_trade['beta']:.3f}")
            pair_kpis[3].metric("p-value Engle–Granger", f"{pair_trade['p_value']:.4f}")
            if not pair_trade["cointegrated"]:
                render_result("Relação não validada", pair_trade["guidance"])
            elif pair_trade["direction"] in {"LONG spread", "SHORT spread"}:
                side_label = "Long spread" if pair_trade["direction"] == "LONG spread" else "Short spread"
                render_result(
                    f"Hipótese de par: {side_label}",
                    f"Long {pair_trade['long']} / short {pair_trade['short']}. {pair_trade['guidance']} "
                    "É uma hipótese estatística, não uma instrução de execução.",
                    "warning",
                )
            else:
                render_result(
                    "Par sem distorção acionável pelo filtro", pair_trade["guidance"] + " A relação histórica não garante convergência futura."
                )
            st.markdown("##### Níveis do spread · não são preços por perna")
            st.caption("Os cortes abaixo só servem como hipótese de pair trade se o teste de cointegração estiver validado; caso contrário, são apenas referências do modelo.")
            pair_levels = pd.DataFrame([
                {"Etapa": "Entrada candidata" if pair_trade["cointegrated"] else "Entrada bloqueada", "Condição Z": f"|Z| ≥ {pair_trade['entry_zscore']:.1f}", "Leitura": "Acima de +Z: short spread · abaixo de −Z: long spread"},
                {"Etapa": "Alvo / zona de saída", "Condição Z": f"|Z| ≤ {pair_trade['exit_zscore']:.1f}", "Leitura": "Spread próximo da média histórica"},
                {"Etapa": "Stop / invalidação", "Condição Z": f"|Z| ≥ {pair_trade['invalidation_zscore']:.1f}", "Leitura": "Hipótese invalidada; reavaliar o modelo"},
            ])
            st.dataframe(
                pair_levels,
                column_config={
                    "Etapa": st.column_config.TextColumn(width="medium"),
                    "Condição Z": st.column_config.TextColumn(width="small"),
                    "Leitura": st.column_config.TextColumn(width="large"),
                },
                hide_index=True,
                use_container_width=True,
                height=168,
            )
            st.caption(
                f"Spread: `{pair_trade['spread_definition']}` · teste p ≤ {pair_trade['coint_limit']:.2f} · "
                f"{pair_trade['observations']} pregões · preço: {pair_trade['price_mode']}"
            )
            st.caption(
                f"O beta informa apenas a proporção histórica do spread; não calcula quantidade de contratos. "
                "Multiplicadores, custos e base dos proxies podem diferir entre instrumentos."
            )
            if pair_trade.get("half_life_days") is not None:
                st.caption(f"Meia-vida estimada do spread: {pair_trade['half_life_days']:.1f} pregões; estimativa histórica, não prazo prometido de convergência.")
            if pair_trade.get("quote_sources"):
                sources = " + ".join(str(value) for value in pair_trade["quote_sources"].values() if value)
                ages = pair_trade.get("quote_ages_seconds", {})
                age_text = " · ".join(
                    f"{label}: {float(ages[key]):.0f}s"
                    for key, label in (("spx", "S&P"), ("nasdaq", "Nasdaq"))
                    if ages.get(key) is not None
                )
                st.caption(
                    f"Fontes das duas pernas: {sources}"
                    + (f" · idade: {age_text}" if age_text else "")
                    + ". Cotações proxy/perpétuas são ancoradas pela variação desde o fechamento; a base pode diferir do índice."
                )
            points = pair_trade.get("chart_points", [])
            if points:
                import plotly.graph_objects as go

                chart = pd.DataFrame(points)
                fig = go.Figure()
                fig.add_hrect(
                    y0=-pair_trade["entry_zscore"], y1=pair_trade["entry_zscore"],
                    fillcolor="rgba(148,163,184,.08)", line_width=0,
                )
                fig.add_hline(y=pair_trade["entry_zscore"], line_dash="dash", line_color="#F87171")
                fig.add_hline(y=-pair_trade["entry_zscore"], line_dash="dash", line_color="#34D399")
                fig.add_hline(y=0, line_color="#64748B", line_width=1)
                fig.add_trace(go.Scatter(
                    x=chart["date"].iloc[:-1], y=chart["zscore"].iloc[:-1],
                    mode="lines", name="Z diário", line={"color": "#38BDF8", "width": 2},
                ))
                fig.add_trace(go.Scatter(
                    x=[chart["date"].iloc[-1]], y=[chart["zscore"].iloc[-1]],
                    mode="markers+text", text=["Atual"], textposition="top center",
                    marker={"symbol": "diamond", "size": 10, "color": "#F8FAFC"},
                    name="Leitura atual",
                ))
                fig.update_layout(
                    height=280, margin={"l": 25, "r": 20, "t": 18, "b": 25},
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0B1220",
                    font={"color": "#CBD5E1"}, showlegend=False,
                    xaxis={"title": "Pregões recentes", "showgrid": False},
                    yaxis={"title": "Z-score do spread", "gridcolor": "#1E293B"},
                )
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
        st.markdown("#### Outros pares estatísticos detectados")
        st.caption("O teste procura relação de longo prazo nos preços diários ajustados e corrige os testes múltiplos por FDR. O q-value ≤ 10% é um filtro estatístico; não garante reversão futura.")
        fmt_quant_df(
            payload.get("cointegration", []),
            ["pair", "block", "direction", "long", "short", "hedge_ratio", "q_value", "zscore", "spread_levels", "half_life", "observations", "quote_freshness", "data_source", "setup"],
            {
                "pair": "Par", "block": "Classe", "direction": "Leitura", "long": "Long", "short": "Short",
                "hedge_ratio": "Beta de ajuste", "q_value": "q-value FDR", "zscore": "Z atual",
                "spread_levels": "Níveis em Z",
                "half_life": "Meia-vida est. (dias)", "observations": "Amostra (pregões)",
                "quote_freshness": "Frescor das pernas", "data_source": "Fontes atuais", "setup": "Conclusão",
            },
            "Nenhum par passou os filtros de cointegração e correção FDR nesta atualização.",
        )
    with tab4:
        st.subheader("Regime de volatilidade")
        st.caption(
            "Compara a volatilidade recente com a referência histórica; compressão e expansão não indicam direção do preço. "
            "Células vazias em medidas de 252 dias indicam histórico insuficiente, não valor zero."
        )
        volatility_rows = payload.get("volatility", [])
        compression_count = sum(str(row.get("regime", "")).casefold().startswith("compress") for row in volatility_rows)
        expansion_count = sum(str(row.get("regime", "")).casefold().startswith("expans") for row in volatility_rows)
        largest_change = max(
            volatility_rows,
            key=lambda row: abs(float(row.get("vol_ratio") or 1) - 1) if row.get("vol_ratio") is not None else float(row.get("vol20") or 0),
            default=None,
        )
        if volatility_rows:
            headline = f"{compression_count} em compressão · {expansion_count} em expansão."
            detail = (
                f"Maior contraste relativo: {largest_change['symbol']} ({largest_change['regime'].lower()}). "
                "A leitura descreve o regime de amplitude, não um sinal de compra ou venda."
            )
        else:
            headline = "Nenhum ativo passou os filtros de regime de volatilidade."
            detail = "A classificação exige histórico e condições mínimas de volatilidade; ausência de linha não significa volatilidade zero."
        render_result(headline, detail, "warning" if expansion_count else "info")
        fmt_quant_df(
            volatility_rows,
            ["symbol", "block", "regime", "price", "vol20", "vol252", "vol_ratio", "z20", "history_observations", "levels_status", "quote_freshness", "data_source", "setup"],
            {
                "symbol": "Ativo", "block": "Classe", "regime": "Regime", "price": "Preço atual",
                "vol20": "Vol. anualizada 20d %", "vol252": "Vol. anualizada 252d %", "vol_ratio": "Razão 20/252",
                "z20": "Z distância MA20", "history_observations": "Amostra (pregões)", "levels_status": "Níveis operacionais",
                "quote_freshness": "Frescor", "data_source": "Fonte do preço", "setup": "Interpretação",
            },
            "Sem leituras de compressão/expansão com os dados disponíveis.",
        )
    with tab2:
        anomaly = payload.get("return_anomaly", {})
        st.markdown("#### S&P 500 × Nasdaq 100 · divergência de retornos")
        st.caption(
            "Spread calculado como retorno do S&P 500 menos beta × retorno do Nasdaq 100. "
            "O beta e a faixa de referência vêm dos últimos 60 pregões alinhados; |Z| ≥ 1,5 indica afastamento estatístico, não garante reversão."
        )
        if not anomaly.get("ready"):
            st.warning(anomaly.get("reason", "Dados insuficientes para calcular a anomalia."))
        else:
            zscore = float(anomaly.get("zscore") or 0.0)
            threshold = float(anomaly.get("threshold") or 1.5)
            is_anomaly = abs(zscore) >= threshold
            anomaly_asset = anomaly.get("anomaly_asset") or (
                "S&P 500" if zscore >= threshold else "Nasdaq 100" if zscore <= -threshold else "Nenhum"
            )
            relative_reading = anomaly.get("relative_reading") or (
                "O retorno do S&P 500 está acima da relação beta-ajustada com o Nasdaq."
                if zscore >= threshold else
                "O S&P 500 está abaixo da relação beta-ajustada com o Nasdaq."
                if zscore <= -threshold else
                "O spread permanece dentro da faixa histórica de referência."
            )
            action_guidance = anomaly.get("action_guidance") or (
                "Manter o par em observação e aguardar o Z começar a recuar em direção a zero."
                if is_anomaly else
                f"Sem par sugerido agora; aguardar o Z ultrapassar +{threshold:.1f} ou -{threshold:.1f}."
            )
            kpi1, kpi2, kpi3, kpi4 = st.columns(4)
            kpi1.metric("S&P 500 · retorno", f"{anomaly['spx_return_pct']:+.2f}%")
            kpi2.metric("Nasdaq 100 · retorno", f"{anomaly['nasdaq_return_pct']:+.2f}%")
            kpi3.metric("Z da divergência", f"{anomaly['zscore']:+.2f}", help="Desvio do retorno relativo ajustado por beta contra a distribuição dos últimos 60 pregões.")
            kpi4.metric("Beta histórico", f"{anomaly['beta']:.2f}")
            if is_anomaly:
                render_result(
                    f"Divergência relativa detectada em {anomaly_asset}",
                    f"{relative_reading} Hipótese a observar: long {anomaly['long']} / short {anomaly['short']}. "
                    f"{action_guidance} Isso não confirma cointegração nem prevê alta isolada da perna comprada.",
                    "warning",
                )
            else:
                render_result(
                    anomaly.get("state", "Sem distorção relevante"),
                    f"{relative_reading} {action_guidance}",
                )

            residual_gap = anomaly["residual_pp"] - anomaly["historical_mean_pp"]
            st.caption(
                f"Spread beta-ajustado: {anomaly['residual_pp']:+.2f} p.p. · "
                f"média dos 60 pregões: {anomaly['historical_mean_pp']:+.2f} p.p. · "
                f"distância da média: {residual_gap:+.2f} p.p."
            )
            source_note = " + ".join(str(value) for value in anomaly.get("quote_sources", {}).values() if value)
            quote_ages = anomaly.get("quote_ages_seconds", {})
            age_note = " · ".join(
                f"{label}: {float(quote_ages[key]):.0f}s"
                for key, label in (("spx", "S&P"), ("nasdaq", "Nasdaq"))
                if quote_ages.get(key) is not None
            )
            st.caption(
                f"Fonte atual: {anomaly['price_mode']}" + (f" ({source_note})" if source_note else "")
                + (f" · idade: {age_note}" if age_note else "")
                + f" · {anomaly['observations']} pregões na janela."
            )
            if anomaly["price_mode"] == "Yahoo · último candle diário":
                st.caption("Base diária, não intradiária; a leitura não deve ser tratada como gatilho ao vivo.")
            else:
                st.caption("Cotações ao vivo usam proxies perpétuos; o beta orienta a relação, mas o tamanho de cada perna não é calculado aqui.")
            points = anomaly.get("chart_points", [])
            if points:
                import plotly.graph_objects as go

                chart = pd.DataFrame(points)
                fig = go.Figure()
                fig.add_hrect(y0=-anomaly["threshold"], y1=anomaly["threshold"], fillcolor="rgba(148,163,184,.08)", line_width=0)
                fig.add_hline(y=anomaly["threshold"], line_dash="dash", line_color="#F87171")
                fig.add_hline(y=-anomaly["threshold"], line_dash="dash", line_color="#34D399")
                fig.add_hline(y=0, line_color="#64748B", line_width=1)
                fig.add_trace(go.Scatter(x=chart["date"], y=chart["zscore"], mode="lines", name="Z da divergência", line={"color": "#38BDF8", "width": 2}))
                fig.add_trace(go.Scatter(
                    x=[chart["date"].iloc[-1]],
                    y=[anomaly["zscore"]],
                    mode="markers+text",
                    text=["Atual"],
                    textposition="top center",
                    marker={"symbol": "diamond", "size": 10, "color": "#F8FAFC", "line": {"color": "#0B1220", "width": 1}},
                    hovertemplate="Z atual: %{y:+.2f}<extra></extra>",
                    showlegend=False,
                ))
                fig.update_layout(
                    height=310, margin={"l": 25, "r": 20, "t": 22, "b": 30},
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0B1220",
                    font={"color": "#CBD5E1"}, showlegend=False,
                    xaxis={"title": "Pregões", "showgrid": False},
                    yaxis={"title": "Z-score", "gridcolor": "#1E293B"},
                )
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


@st.cache_data(ttl=60, show_spinner=False)
def load_crypto_terminal_payload(refresh_key: int = 0):
    """Load public crypto sources and deterministic regime snapshot."""
    from execution.crypto_bgeometrics import fetch_bgeometrics_snapshot
    from execution.crypto_binance import fetch_binance_crypto_snapshot
    from execution.crypto_bgeometrics import fetch_bgeometrics_balanced_price_history
    from execution.crypto_coingecko import fetch_coingecko_crypto_snapshot
    from execution.crypto_defillama import fetch_defillama_crypto_snapshot
    from execution.crypto_fear_greed import fetch_fear_greed_snapshot
    from execution.crypto_regime import calculate_crypto_regime
    from execution.crypto_signals import build_crypto_operational_dashboard

    binance = fetch_binance_crypto_snapshot()
    coingecko = fetch_coingecko_crypto_snapshot()
    fear_greed = fetch_fear_greed_snapshot()
    defillama = fetch_defillama_crypto_snapshot()
    bgeometrics = fetch_bgeometrics_snapshot()
    balanced_payload = fetch_bgeometrics_balanced_price_history(days=730)
    balanced_data = balanced_payload.get("data", {}) if isinstance(balanced_payload, dict) else {}
    balanced_latest = balanced_data.get("latest") or {}
    if isinstance(bgeometrics, dict):
        bgeometrics = dict(bgeometrics)
        bgeometrics_data = dict(bgeometrics.get("data") or {})
        bgeometrics_data["balanced_price"] = balanced_latest.get("balancedPrice")
        bgeometrics_data["balanced_price_date"] = balanced_latest.get("date")
        btc_assets = ((binance or {}).get("data") or {}).get("assets") or []
        btc_row = next((row for row in btc_assets if row.get("symbol") == "BTCUSDT"), {})
        btc_price = float((btc_row or {}).get("price") or 0)
        bgeometrics_data["btc_price"] = btc_price or None
        realized_price = float(bgeometrics_data.get("realized_price") or 0)
        balanced_price = float(bgeometrics_data.get("balanced_price") or 0)
        bgeometrics_data["realized_gap_pct"] = (btc_price / realized_price - 1) * 100 if btc_price and realized_price else None
        bgeometrics_data["balanced_gap_pct"] = (btc_price / balanced_price - 1) * 100 if btc_price and balanced_price else None
        bgeometrics["data"] = bgeometrics_data
    regime = calculate_crypto_regime(binance, coingecko, fear_greed, defillama, bgeometrics)
    operational = build_crypto_operational_dashboard(binance, regime, coingecko)
    return {
        "binance": binance,
        "coingecko": coingecko,
        "fear_greed": fear_greed,
        "defillama": defillama,
        "bgeometrics": bgeometrics,
        "balanced_price": balanced_payload,
        "regime": regime,
        "operational": operational,
    }


@st.cache_data(ttl=30, show_spinner=False)
def load_cryptodash_quotes(refresh_key: int = 0):
    from execution.cryptodash import fetch_cryptodash_quotes

    return fetch_cryptodash_quotes()


@st.cache_resource(show_spinner=False)
def get_cryptodash_realtime_hub():
    from execution.cryptodash_ws import CryptoDashRealtimeHub

    return CryptoDashRealtimeHub()


@st.cache_data(ttl=21600, show_spinner=False)
def load_crypto_mvrv_history(refresh_key: int = 0):
    """Load MVRV history lazily so this optional chart never blocks app boot."""
    try:
        from execution.crypto_bgeometrics import fetch_bgeometrics_mvrv_zscore_history

        return fetch_bgeometrics_mvrv_zscore_history(days=6000)
    except Exception as exc:
        return {
            "source": "BGeometrics",
            "status": "error",
            "data": {"points": []},
            "warnings": [f"Historico MVRV indisponivel: {exc}"],
        }


@st.cache_data(ttl=21600, show_spinner=False)
def load_crypto_balanced_price_history(refresh_key: int = 0):
    """Load the public daily Balanced Price series with a long cache."""
    try:
        from execution.crypto_bgeometrics import fetch_bgeometrics_balanced_price_history

        return fetch_bgeometrics_balanced_price_history(days=730)
    except Exception as exc:
        return {
            "source": "BGeometrics public API",
            "status": "error",
            "data": {"points": [], "latest": {}},
            "warnings": [f"Balanced Price indisponivel: {exc}"],
        }


@st.cache_data(ttl=86400, show_spinner=False)
def load_crypto_rainbow_chart(refresh_key: int = 0):
    """Load Bitcoin Rainbow Chart lazily to avoid slowing app boot."""
    try:
        from execution.crypto_bgeometrics import fetch_bgeometrics_rainbow_chart

        return fetch_bgeometrics_rainbow_chart()
    except Exception as exc:
        return {
            "source": "BGeometrics",
            "status": "error",
            "data": {"points": []},
            "warnings": [f"Rainbow Chart indisponivel: {exc}"],
        }


def update_usdt_dominance_flow(usdt_dom: float | None) -> dict[str, Any]:
    """Persist a lightweight USDT dominance trail and classify cash flow."""
    if usdt_dom is None:
        return {
            "status": "Sem dado",
            "cls": "neutral",
            "delta": None,
            "text": "Aguardando market cap de USDT e mercado cripto.",
            "history": [],
        }
    path = os.path.join(LOCAL_TMP_DIR, "crypto_usdt_dominance_history.json")
    os.makedirs(LOCAL_TMP_DIR, exist_ok=True)
    history: list[dict[str, Any]] = []
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                history = loaded
    except Exception:
        history = []

    now_ts = time.time()
    last = history[-1] if history else {}
    try:
        last_value = float(last.get("value")) if isinstance(last, dict) and last.get("value") is not None else None
    except Exception:
        last_value = None
    delta = None if last_value is None else float(usdt_dom) - float(last_value)
    if not history or abs(float(usdt_dom) - float(last_value or 0)) >= 0.001 or now_ts - float(last.get("ts") or 0) > 900:
        history.append({
            "ts": now_ts,
            "updated_at": datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m-%d %H:%M:%S"),
            "value": round(float(usdt_dom), 4),
        })
        history = history[-3000:]
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(history, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    lookback_seconds = 15 * 24 * 60 * 60
    window_rows = [
        row for row in history
        if isinstance(row, dict) and now_ts - float(row.get("ts") or 0) <= lookback_seconds and row.get("value") is not None
    ]
    window_values = []
    for row in window_rows:
        try:
            window_values.append(float(row.get("value")))
        except Exception:
            continue
    high_15d = max(window_values) if window_values else float(usdt_dom)
    low_15d = min(window_values) if window_values else float(usdt_dom)
    distance_from_high = float(usdt_dom) - high_15d
    distance_from_low = float(usdt_dom) - low_15d
    range_15d = high_15d - low_15d
    near_high = abs(distance_from_high) <= 0.05
    near_low = abs(distance_from_low) <= 0.05
    flow_context = "Aguardando janela de 15 dias ganhar historico."
    if len(window_values) >= 2:
        if near_high and (delta or 0) > 0:
            flow_context = "USDT perto/rompendo maxima de 15d: realizacao em cripto e caixa aumentando."
        elif near_high:
            flow_context = "USDT perto da maxima de 15d: mercado ainda com caixa defensivo elevado."
        elif (delta or 0) < -0.05 and range_15d > 0:
            flow_context = "USDT afastando da maxima de 15d: caixa saindo de stable e voltando para cripto."
        elif near_low:
            flow_context = "USDT perto da minima de 15d: caixa em stable comprimido, apetite por cripto maior."
        elif (delta or 0) > 0.05:
            flow_context = "USDT subindo dentro da janela de 15d: fluxo marginal indo para stable."

    if delta is None:
        return {
            "status": "Monitorando",
            "cls": "neutral",
            "delta": None,
            "high_15d": high_15d,
            "low_15d": low_15d,
            "distance_from_high": distance_from_high,
            "flow_context": flow_context,
            "text": "Primeira leitura registrada. Proxima atualizacao define fluxo.",
            "history": history,
        }
    if delta >= 0.08:
        status, cls = "Caixa subindo", "bad"
        text = "USDT dominance subiu: dinheiro realizando cripto e indo para stable/caixa."
    elif delta <= -0.08:
        status, cls = "Caixa saindo", "good"
        text = "USDT dominance caiu: dinheiro saindo de stable e entrando em cripto."
    elif delta > 0:
        status, cls = "Leve defesa", "warn"
        text = "USDT dominance subiu pouco; fluxo marginal mais defensivo."
    elif delta < 0:
        status, cls = "Leve risco", "good"
        text = "USDT dominance caiu pouco; fluxo marginal favorece risco cripto."
    else:
        status, cls = "Estavel", "neutral"
        text = "USDT dominance sem mudanca relevante."
    return {
        "status": status,
        "cls": cls,
        "delta": delta,
        "high_15d": high_15d,
        "low_15d": low_15d,
        "distance_from_high": distance_from_high,
        "flow_context": flow_context,
        "text": f"{text} {flow_context}",
        "history": history,
    }


def _crypto_mini_chart_html(symbol: str, asset: dict[str, Any], uid: str) -> str:
    candles = asset.get("candles_1h") or []
    chart_candles = [
        {
            "time": int(row.get("time") or 0),
            "open": float(row.get("open") or 0),
            "high": float(row.get("high") or 0),
            "low": float(row.get("low") or 0),
            "close": float(row.get("close") or 0),
        }
        for row in candles
        if row.get("time") and row.get("open") and row.get("high") and row.get("low") and row.get("close")
    ][-72:]
    payload = json.dumps({"candles": chart_candles}, ensure_ascii=False)
    safe_symbol = html.escape(symbol.replace("USDT", ""))
    change = float(asset.get("change_pct_24h") or 0)
    change_cls = "pos" if change >= 0 else "neg"
    return f"""
    <div class="crypto-mini-card">
      <div class="crypto-mini-head"><b>{safe_symbol}</b><span class="{change_cls}">{change:+.2f}%</span><em>1h</em></div>
      <div id="crypto-mini-{uid}" class="crypto-mini-chart"></div>
    </div>
    <script>
    (function() {{
      const payload = {payload};
      const root = document.getElementById("crypto-mini-{uid}");
      if (!root || !window.LightweightCharts || !payload.candles || !payload.candles.length) return;
      const chart = LightweightCharts.createChart(root, {{
        layout: {{ background: {{ color: "#030712" }}, textColor: "#AAB7C4" }},
        grid: {{ vertLines: {{ color: "rgba(148,163,184,.08)" }}, horzLines: {{ color: "rgba(148,163,184,.08)" }} }},
        rightPriceScale: {{ borderVisible: false }},
        timeScale: {{ borderVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 3 }},
        crosshair: {{ mode: 1 }},
        handleScroll: false,
        handleScale: false,
      }});
      let series;
      if (chart.addSeries && LightweightCharts.AreaSeries) {{
        series = chart.addSeries(LightweightCharts.AreaSeries, {{
          lineColor: "{'#00D084' if change >= 0 else '#FF5D5D'}",
          topColor: "{'rgba(0,208,132,.30)' if change >= 0 else 'rgba(255,93,93,.28)'}",
          bottomColor: "rgba(3,7,18,0)",
          lineWidth: 2,
        }});
      }} else {{
        series = chart.addAreaSeries({{
          lineColor: "{'#00D084' if change >= 0 else '#FF5D5D'}",
          topColor: "{'rgba(0,208,132,.30)' if change >= 0 else 'rgba(255,93,93,.28)'}",
          bottomColor: "rgba(3,7,18,0)",
          lineWidth: 2,
        }});
      }}
      series.setData(payload.candles.map(c => {{ return {{ time: c.time, value: c.close }}; }}));
      chart.timeScale().fitContent();
      new ResizeObserver(function() {{ chart.applyOptions({{ width: root.clientWidth }}); }}).observe(root);
    }})();
    </script>
    """


def _render_crypto_mvrv_chart(points: list[dict[str, Any]], balanced_points: list[dict[str, Any]] | None = None) -> None:
    chart_points = [
        {
            "time": int(row.get("time") or 0),
            "btc_price": float(row.get("btc_price") or 0),
            "realized_price": float(row.get("realized_price") or 0),
        }
        for row in points
        if row.get("time") and row.get("btc_price") and row.get("realized_price")
    ][-730:]
    if not chart_points:
        st.markdown("<div class='crypto-empty'>Sem historico BTC / Realized Price disponivel agora.</div>", unsafe_allow_html=True)
        return

    import plotly.graph_objects as go

    df = pd.DataFrame(chart_points)
    df["date"] = pd.to_datetime(df["time"], unit="s", utc=True)
    balanced_by_date = {
        str(row.get("date")): float(row.get("balancedPrice") or 0)
        for row in (balanced_points or [])
        if row.get("date") and float(row.get("balancedPrice") or 0) > 0
    }
    df["date_key"] = df["date"].dt.strftime("%Y-%m-%d")
    df["balanced_price"] = df["date_key"].map(balanced_by_date)
    latest_btc = float(chart_points[-1]["btc_price"] or 0)
    latest_realized = float(chart_points[-1]["realized_price"] or 0)
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["date"],
        y=df["btc_price"],
        mode="lines",
        name="BTC Price",
        line={"color": "#F8FAFC", "width": 2},
        hovertemplate="%{x|%d/%m/%Y}<br>BTC: US$ %{y:,.0f}<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=df["date"],
        y=df["realized_price"],
        mode="lines",
        name="Realized Price",
        line={"color": "#22D3EE", "width": 2},
        hovertemplate="%{x|%d/%m/%Y}<br>Realized: US$ %{y:,.0f}<extra></extra>",
    ))
    if df["balanced_price"].notna().any():
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df["balanced_price"],
            mode="lines",
            name="Balanced Price",
            line={"color": "#F59E0B", "width": 2},
            connectgaps=True,
            hovertemplate="%{x|%d/%m/%Y}<br>Balanced: US$ %{y:,.0f}<extra></extra>",
        ))
    fig.update_layout(
        height=470,
        margin={"l": 10, "r": 22, "t": 8, "b": 10},
        paper_bgcolor="#050B14",
        plot_bgcolor="#050B14",
        font={"color": "#AAB7C4"},
        legend={"orientation": "h", "y": -0.08, "x": 0.01, "font": {"size": 11}},
        xaxis={"gridcolor": "rgba(148,163,184,.08)", "zeroline": False},
    )
    fig.update_yaxes(
        type="log",
        title_text="BTC / Realized Price",
        gridcolor="rgba(148,163,184,.08)",
        zeroline=False,
        tickprefix="US$ ",
    )
    st.markdown(
        f"""
    <div class="crypto-mvrv-card">
      <div class="crypto-mvrv-head">
        <div><span class="crypto-label">Bitcoin: BTC vs Realized Price</span><b>US$ {latest_btc:,.0f}</b></div>
        <div class="crypto-mvrv-legend">
          <span class="green">BTC</span>
          <span class="yellow">Realized US$ {latest_realized:,.0f}</span>
          <span class="orange">Balanced Price</span>
        </div>
      </div>
    </div>
        """,
        unsafe_allow_html=True,
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def _render_crypto_rainbow_chart(points: list[dict[str, Any]]) -> None:
    chart_points = [
        {
            "time": int(row.get("time") or 0),
            "price": float(row.get("price") or 0),
            "band_index": int(float(row.get("band_index") or 0)),
            "band_label": str(row.get("band_label") or "---"),
            **{f"band{i}": float(row.get(f"band{i}") or 0) for i in range(1, 10)},
        }
        for row in points
        if row.get("time") and row.get("price")
    ]
    if not chart_points:
        st.markdown("<div class='crypto-empty'>Sem historico Rainbow Chart disponivel agora.</div>", unsafe_allow_html=True)
        return

    import plotly.graph_objects as go

    df = pd.DataFrame(chart_points)
    df["date"] = pd.to_datetime(df["time"], unit="s", utc=True)
    latest = chart_points[-1]
    zone_label = sanitize_text(latest.get("band_label", "---"))
    zone_idx = int(latest.get("band_index") or 0)
    price = float(latest.get("price") or 0)
    band_colors = [
        "rgba(0,208,132,.16)",
        "rgba(45,255,170,.14)",
        "rgba(125,211,252,.13)",
        "rgba(255,203,107,.14)",
        "rgba(255,176,32,.15)",
        "rgba(255,138,76,.16)",
        "rgba(255,93,93,.17)",
        "rgba(190,24,93,.18)",
    ]
    fig = go.Figure()
    for idx in range(1, 9):
        lower = f"band{idx}"
        upper = f"band{idx + 1}"
        if not (df[lower] > 0).any() or not (df[upper] > 0).any():
            continue
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df[upper],
            mode="lines",
            line={"width": 0},
            showlegend=False,
            hoverinfo="skip",
        ))
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df[lower],
            mode="lines",
            line={"width": 0},
            fill="tonexty",
            fillcolor=band_colors[idx - 1],
            name=f"Banda {idx}",
            hoverinfo="skip",
        ))
    for idx, color in [(1, "#00D084"), (3, "#22D3EE"), (5, "#FFB020"), (7, "#FF5D5D"), (9, "#BE185D")]:
        col = f"band{idx}"
        if (df[col] > 0).any():
            fig.add_trace(go.Scatter(
                x=df["date"],
                y=df[col],
                mode="lines",
                name=col.upper(),
                line={"color": color, "width": 1, "dash": "dot"},
                hovertemplate="%{x|%d/%m/%Y}<br>%{y:,.0f}<extra></extra>",
            ))
    fig.add_trace(go.Scatter(
        x=df["date"],
        y=df["price"],
        mode="lines",
        name="BTC",
        line={"color": "#F8FAFC", "width": 2.2},
        hovertemplate="%{x|%d/%m/%Y}<br>BTC: US$ %{y:,.0f}<extra></extra>",
    ))
    fig.update_layout(
        height=500,
        margin={"l": 10, "r": 22, "t": 8, "b": 10},
        paper_bgcolor="#050B14",
        plot_bgcolor="#050B14",
        font={"color": "#AAB7C4"},
        legend={"orientation": "h", "y": -0.08, "x": 0.01, "font": {"size": 10}},
        xaxis={"gridcolor": "rgba(148,163,184,.08)", "zeroline": False},
        yaxis={
            "type": "log",
            "title": "BTC Rainbow",
            "gridcolor": "rgba(148,163,184,.08)",
            "zeroline": False,
            "tickprefix": "US$ ",
        },
    )
    st.markdown(
        f"""
    <div class="crypto-mvrv-card">
      <div class="crypto-mvrv-head">
        <div><span class="crypto-label">Bitcoin Rainbow Chart</span><b>US$ {price:,.0f}</b></div>
        <div class="crypto-mvrv-legend">
          <span class="green">zona {zone_idx}</span>
          <span class="yellow">{zone_label}</span>
          <span class="red">ciclo</span>
        </div>
      </div>
    </div>
        """,
        unsafe_allow_html=True,
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def _render_crypto_mvrv_pricing_bands_chart(points: list[dict[str, Any]]) -> None:
    chart_points = [
        {
            "time": int(row.get("time") or 0),
            "btc_price": float(row.get("btc_price") or 0),
            "realized_price": float(row.get("realized_price") or 0),
            "mvrv": float(row.get("mvrv") or 0),
        }
        for row in points
        if row.get("time") and row.get("btc_price") and row.get("realized_price")
    ]
    if not chart_points:
        st.markdown("<div class='crypto-empty'>Sem dados suficientes para MVRV Pricing Bands agora.</div>", unsafe_allow_html=True)
        return

    import plotly.graph_objects as go

    df = pd.DataFrame(chart_points)
    df["date"] = pd.to_datetime(df["time"], unit="s", utc=True)
    if not (df["mvrv"] > 0).any():
        df["mvrv"] = df["btc_price"] / df["realized_price"].replace({0: pd.NA})

    valid_mvrv = df.loc[df["mvrv"] > 0, "mvrv"]
    if len(valid_mvrv) < 365:
        st.markdown("<div class='crypto-empty'>Historico insuficiente para calcular bandas estatisticas do MVRV.</div>", unsafe_allow_html=True)
        return
    mvrv_mean = float(valid_mvrv.mean())
    mvrv_std = float(valid_mvrv.std())
    if not mvrv_std or pd.isna(mvrv_std):
        st.markdown("<div class='crypto-empty'>Desvio do MVRV indisponivel para calcular bandas.</div>", unsafe_allow_html=True)
        return

    band_defs = [
        ("-1.0sd", -1.0, "#10B981", "solid"),
        ("-0.5sd", -0.5, "#34D399", "solid"),
        ("Mean", 0.0, "#F59E0B", "solid"),
        ("+0.5sd", 0.5, "#60A5FA", "solid"),
        ("+1.0sd", 1.0, "#8B5CF6", "solid"),
        ("+2.0sd", 2.0, "#FB7185", "solid"),
    ]
    for label, sigma, _color, _dash in band_defs:
        multiple = max(0.05, mvrv_mean + (mvrv_std * sigma))
        df[f"band_{label}"] = df["realized_price"] * multiple

    latest = chart_points[-1]
    latest_btc = float(latest.get("btc_price") or 0)
    latest_realized = float(latest.get("realized_price") or 0)
    latest_mvrv = float(latest.get("mvrv") or (latest_btc / latest_realized if latest_realized else 0))
    latest_sigma = (latest_mvrv - mvrv_mean) / mvrv_std if mvrv_std else 0
    if latest_sigma >= 2:
        zone, zone_cls, zone_text = "Euforia / risco alto", "red", "Preco esticado contra o realized price."
    elif latest_sigma >= 1:
        zone, zone_cls, zone_text = "Aquecido", "yellow", "Ciclo positivo, mas com assimetria menor."
    elif latest_sigma >= -0.5:
        zone, zone_cls, zone_text = "Neutro construtivo", "green", "Mercado acima do realized price."
    else:
        zone, zone_cls, zone_text = "Acumulacao / desconto", "green", "Preco abaixo ou perto do realized price."

    fig = go.Figure()
    fill_pairs = [
        ("band_-1.0sd", "band_-0.5sd", "rgba(16,185,129,.10)"),
        ("band_-0.5sd", "band_Mean", "rgba(52,211,153,.08)"),
        ("band_Mean", "band_+0.5sd", "rgba(245,158,11,.08)"),
        ("band_+0.5sd", "band_+1.0sd", "rgba(96,165,250,.09)"),
        ("band_+1.0sd", "band_+2.0sd", "rgba(244,63,94,.12)"),
    ]
    for lower, upper, fill_color in fill_pairs:
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df[upper],
            mode="lines",
            line={"width": 0},
            showlegend=False,
            hoverinfo="skip",
        ))
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df[lower],
            mode="lines",
            line={"width": 0},
            fill="tonexty",
            fillcolor=fill_color,
            showlegend=False,
            hoverinfo="skip",
        ))

    fig.add_trace(go.Scatter(
        x=df["date"],
        y=df["realized_price"],
        mode="lines",
        name="Realized Price",
        line={"color": "#22D3EE", "width": 2},
        hovertemplate="%{x|%d/%m/%Y}<br>Realized: US$ %{y:,.0f}<extra></extra>",
    ))
    for label, _sigma, color, dash in band_defs:
        fig.add_trace(go.Scatter(
            x=df["date"],
            y=df[f"band_{label}"],
            mode="lines",
            name=label,
            line={"color": color, "width": 1.5, "dash": dash},
            hovertemplate=f"%{{x|%d/%m/%Y}}<br>{label}: US$ %{{y:,.0f}}<extra></extra>",
        ))
    fig.add_trace(go.Scatter(
        x=df["date"],
        y=df["btc_price"],
        mode="lines",
        name="BTC Price",
        line={"color": "#F8FAFC", "width": 2.4},
        hovertemplate="%{x|%d/%m/%Y}<br>BTC: US$ %{y:,.0f}<extra></extra>",
    ))

    fig.update_layout(
        height=520,
        margin={"l": 10, "r": 22, "t": 8, "b": 10},
        paper_bgcolor="#050B14",
        plot_bgcolor="#050B14",
        font={"color": "#AAB7C4"},
        legend={"orientation": "h", "y": -0.08, "x": 0.01, "font": {"size": 10}},
        xaxis={"gridcolor": "rgba(148,163,184,.08)", "zeroline": False},
        yaxis={
            "type": "log",
            "title": "MVRV Pricing Bands",
            "gridcolor": "rgba(148,163,184,.08)",
            "zeroline": False,
            "tickprefix": "US$ ",
        },
    )
    st.markdown(
        f"""
    <div class="crypto-mvrv-card">
      <div class="crypto-mvrv-head">
        <div>
          <span class="crypto-label">Bitcoin MVRV Pricing Bands</span>
          <b>US$ {latest_btc:,.0f}</b>
          <small style="display:block;color:#8EA3B8;margin-top:5px;">MVRV {latest_mvrv:.2f}x | z {latest_sigma:+.2f}sd | Realized US$ {latest_realized:,.0f}</small>
        </div>
        <div class="crypto-mvrv-legend">
          <span class="{zone_cls}">{sanitize_text(zone)}</span>
          <span class="yellow">{sanitize_text(zone_text)}</span>
        </div>
      </div>
    </div>
        """,
        unsafe_allow_html=True,
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def pagina_crypto_terminal():
    """Crypto Terminal phase 1: public crypto data, regime and source health."""
    st.title("Crypto Terminal")
    st.caption("Fase 1 adaptada: Binance, CoinGecko, Alternative.me e DefiLlama com leitura local de regime cripto.")

    col_refresh, col_note = st.columns([1, 4])
    with col_refresh:
        if st.button("Atualizar Crypto", type="primary", use_container_width=True, key="crypto_terminal_refresh"):
            st.session_state["crypto_terminal_refresh_key"] = st.session_state.get("crypto_terminal_refresh_key", 0) + 1
            load_crypto_terminal_payload.clear()
    with col_note:
        st.caption("Sem chaves privadas, sem wallet e sem dados sensiveis. Somente fontes publicas e cache local.")

    refresh_key = int(st.session_state.get("crypto_terminal_refresh_key", 0))
    try:
        payload = load_crypto_terminal_payload(refresh_key)
    except Exception as e:
        st.error(f"Nao foi possivel carregar o Crypto Terminal agora: {e}")
        return

    binance = payload.get("binance", {})
    coingecko = payload.get("coingecko", {})
    fear_greed = payload.get("fear_greed", {})
    defillama = payload.get("defillama", {})
    bgeometrics = payload.get("bgeometrics", {})
    regime = payload.get("regime", {})
    operational = payload.get("operational", {})
    binance_data = binance.get("data", {}) if isinstance(binance, dict) else {}
    coingecko_data = coingecko.get("data", {}) if isinstance(coingecko, dict) else {}
    defillama_data = defillama.get("data", {}) if isinstance(defillama, dict) else {}
    bgeometrics_data = bgeometrics.get("data", {}) if isinstance(bgeometrics, dict) else {}
    fear_data = fear_greed.get("data", {}) if isinstance(fear_greed, dict) else {}

    def _num(value, default=0.0):
        try:
            if value is None:
                return default
            return float(value)
        except Exception:
            return default

    symbols = {
        str(item.get("symbol")): item
        for item in (binance_data.get("assets") or [])
        if isinstance(item, dict) and item.get("symbol")
    }
    if not symbols:
        import time as _time
        now_ts = int(_time.time())
        for item in (coingecko_data.get("markets") or [])[:20]:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").upper()
            if not symbol:
                continue
            spark = ((item.get("sparkline_in_7d") or {}).get("price") or [])[-80:]
            candles = []
            for idx, price in enumerate(spark):
                px = _num(price)
                if px <= 0:
                    continue
                candles.append({
                    "time": now_ts - (len(spark) - idx) * 3600,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "volume": 0,
                })
            symbols[f"{symbol}USDT"] = {
                "symbol": f"{symbol}USDT",
                "price": _num(item.get("current_price")),
                "change_pct_24h": _num(item.get("price_change_percentage_24h")),
                "quote_volume": _num(item.get("total_volume")),
                "high_24h": _num(item.get("high_24h")),
                "low_24h": _num(item.get("low_24h")),
                "funding_rate": 0,
                "candles_1h": candles,
                "trend_80h_pct": _num(item.get("price_change_percentage_7d_in_currency")),
            }
    coingecko_symbol_index = {}
    for item in coingecko_data.get("markets") or []:
        if not isinstance(item, dict):
            continue
        symbol_key = str(item.get("symbol") or "").upper()
        if symbol_key:
            coingecko_symbol_index[f"{symbol_key}USDT"] = item
    for symbol_key, asset in list(symbols.items()):
        cg_item = coingecko_symbol_index.get(symbol_key)
        if not isinstance(cg_item, dict):
            continue
        asset["change_pct_1h"] = _num(cg_item.get("price_change_percentage_1h_in_currency"), asset.get("change_pct_1h", 0))
        asset["change_pct_7d"] = _num(cg_item.get("price_change_percentage_7d_in_currency"), asset.get("change_pct_7d", asset.get("trend_80h_pct", 0)))
        asset["change_pct_30d"] = _num(cg_item.get("price_change_percentage_30d_in_currency"), asset.get("change_pct_30d", 0))
        asset["market_cap"] = _num(cg_item.get("market_cap"), asset.get("market_cap", 0))
        asset["total_volume"] = _num(cg_item.get("total_volume"), asset.get("quote_volume", 0))
    if not isinstance(operational, dict) or not operational.get("ranking"):
        try:
            from execution.crypto_signals import build_crypto_operational_dashboard
            operational = build_crypto_operational_dashboard(binance, regime, coingecko)
        except Exception:
            operational = {}

    def _money(value, decimals=2):
        value = _num(value)
        if abs(value) >= 1_000_000_000:
            return f"US$ {value / 1_000_000_000:.2f}B"
        if abs(value) >= 1_000_000:
            return f"US$ {value / 1_000_000:.2f}M"
        return f"US$ {value:,.{decimals}f}"

    def _pct(value):
        value = _num(value)
        cls = "pos" if value >= 0 else "neg"
        return f"<span class='{cls}'>{value:+.2f}%</span>"

    def _plain_pct(value):
        return f"{_num(value):+.2f}%"

    def _bias_class(value):
        text = str(value or "").lower()
        if "risk-on" in text or "comprador" in text or "momentum" in text:
            return "good"
        if "risk-off" in text or "vendedora" in text or "estresse" in text:
            return "bad"
        if "repique" in text or "correcao" in text or "alavancagem" in text:
            return "warn"
        return "neutral"

    def _score_class(value):
        score_value = _num(value)
        if score_value >= 68:
            return "good"
        if score_value <= 38:
            return "bad"
        return "warn"

    def _mvrv_zone(value):
        z = _num(value, None)
        if z is None or z == 0:
            return "Sem dado", "neutral", "Aguardando BGeometrics/cache."
        if z < 0:
            return "Acumulacao profunda", "good", "Bitcoin negociando abaixo do valor realizado ajustado."
        if z < 2:
            return "Saudavel", "good", "Zona historicamente construtiva para ciclo."
        if z < 4:
            return "Neutro / aquecendo", "warn", "Risco de ciclo ainda controlado, mas monitorar aceleracao."
        if z < 7:
            return "Risco de ciclo", "bad", "On-chain aquecido; reduzir complacencia em beta cripto."
        return "Euforia", "bad", "Zona historicamente associada a assimetria pior para novas compras."

    def _onchain_metric_zone(metric, value):
        v = _num(value, None)
        if v is None or (v == 0 and metric not in {"mvrv_z_score"}):
            return "Sem dado", "neutral", "Aguardando leitura."
        if metric == "mvrv_z_score":
            if v < 0:
                return "Acumulacao", "good", "Abaixo de 0 sugere assimetria historicamente favoravel."
            if v < 2:
                return "Saudavel", "good", "Ciclo construtivo, sem euforia on-chain."
            if v < 4:
                return "Aquecendo", "warn", "Risco ainda moderado, monitorar aceleracao."
            return "Risco", "bad", "Valuation de ciclo exige cautela."
        if metric == "mvrv":
            if v < 1:
                return "Desconto", "good", "Preco abaixo do realizado."
            if v < 1.8:
                return "Saudavel", "good", "Lucro agregado controlado."
            if v < 3:
                return "Aquecendo", "warn", "Lucro agregado ja relevante."
            return "Euforia", "bad", "Lucro agregado historicamente esticado."
        if metric == "mayer_multiple":
            if v < 0.8:
                return "Desconto", "good", "BTC abaixo da media longa; ciclo frio."
            if v < 1.7:
                return "Neutro", "neutral", "Preco dentro de faixa normal vs media longa."
            if v < 2.4:
                return "Aquecendo", "warn", "Preco acelerando contra media longa."
            return "Risco", "bad", "Zona historicamente esticada."
        if metric == "puell_multiple":
            if v < 0.6:
                return "Miner stress", "good", "Receita dos mineradores comprimida; zona de acumulacao."
            if v < 2:
                return "Normal", "neutral", "Sem excesso minerador relevante."
            if v < 3:
                return "Aquecendo", "warn", "Receita mineradora elevada."
            return "Euforia", "bad", "Excesso minerador de ciclo."
        if metric == "aviv":
            if v < 0.75:
                return "Desconto", "good", "Preco descontado vs valor ativo."
            if v < 1.5:
                return "Saudavel", "good", "Valuation ativo sem estresse."
            if v < 2:
                return "Aquecendo", "warn", "Valuation ativo em expansao."
            return "Risco", "bad", "Valuation ativo esticado."
        if metric == "fear_greed":
            if v <= 25:
                return "Medo", "warn", "Sentimento defensivo; pode indicar stress."
            if v < 55:
                return "Neutro", "neutral", "Sentimento sem excesso."
            if v < 75:
                return "Apetite", "good", "Sentimento favoravel ao risco."
            return "Ganancia", "bad", "Sentimento esticado."
        if metric in {"active_addresses", "hashrate"}:
            return "Online", "good", "Dado de rede carregado para contexto."
        return "Monitorado", "neutral", "Metrica acompanhada no painel."

    def _compact_number(value):
        v = _num(value, None)
        if v is None:
            return "---"
        if abs(v) >= 1_000_000_000:
            return f"{v / 1_000_000_000:.2f}B"
        if abs(v) >= 1_000_000:
            return f"{v / 1_000_000:.2f}M"
        if abs(v) >= 1_000:
            return f"{v / 1_000:.1f}K"
        return f"{v:.2f}"

    def _onchain_heatmap_html(data):
        metrics = [
            ("mvrv_z_score", "MVRV Z", "{:.2f}"),
            ("mvrv", "MVRV", "{:.2f}x"),
            ("mayer_multiple", "Mayer", "{:.2f}x"),
            ("puell_multiple", "Puell", "{:.2f}"),
            ("aviv", "AVIV", "{:.2f}"),
            ("fear_greed", "Fear & Greed", "{:.0f}"),
            ("active_addresses", "Enderecos ativos", None),
            ("hashrate", "Hashrate", None),
        ]
        cards = []
        for key, label, fmt in metrics:
            value = _num(data.get(key), None)
            zone, cls, text = _onchain_metric_zone(key, value)
            display = "---" if value is None else (_compact_number(value) if fmt is None else fmt.format(value))
            cards.append(
                "<div class='crypto-onchain-tile {cls}'>"
                "<div><span>{label}</span><b>{display}</b></div>"
                "<em>{zone}</em>"
                "<small>{text}</small>"
                "</div>".format(
                    cls=cls,
                    label=sanitize_text(label),
                    display=sanitize_text(display),
                    zone=sanitize_text(zone),
                    text=sanitize_text(text),
                )
            )
        return "".join(cards)

    def _rotation_cards_html(rows):
        cards = []
        for row in rows[:8]:
            bias = sanitize_text(row.get("vies", "Neutro"))
            change_cls = "pos" if _num(row.get("change_24h")) >= 0 else "neg"
            trend_cls = "pos" if _num(row.get("trend_80h")) >= 0 else "neg"
            cards.append(
                "<div class='crypto-class-card'>"
                "<div class='crypto-class-top'>"
                f"<b>{sanitize_text(row.get('classe', '---'))}</b>"
                f"<span class='crypto-chip {_bias_class(bias)}'>{bias}</span>"
                "</div>"
                f"<div class='crypto-class-score {_score_class(row.get('score'))}'>{_num(row.get('score')):.1f}</div>"
                "<div class='crypto-class-metrics'>"
                f"<span>24h <strong class='{change_cls}'>{_plain_pct(row.get('change_24h'))}</strong></span>"
                f"<span>Tend. <strong class='{trend_cls}'>{_plain_pct(row.get('trend_80h'))}</strong></span>"
                f"<span>Vol <strong>{_num(row.get('vol_realizada')):.2f}%</strong></span>"
                f"<span>Lider <strong>{sanitize_text(row.get('lider', '---'))}</strong></span>"
                "</div>"
                "</div>"
            )
        return "".join(cards)

    def _ranking_cards_html(rows, mode="leader"):
        cards = []
        for row in rows[:5]:
            score_cls = _score_class(row.get("score"))
            change_cls = "pos" if _num(row.get("change_24h")) >= 0 else "neg"
            trend_cls = "pos" if _num(row.get("trend_80h")) >= 0 else "neg"
            rel_cls = "pos" if _num(row.get("relative_to_btc_24h")) >= 0 else "neg"
            cards.append(
                "<div class='crypto-rank-card'>"
                "<div class='crypto-rank-head'>"
                "<div>"
                f"<b>{sanitize_text(row.get('symbol', '---'))}</b>"
                f"<small>{sanitize_text(row.get('subclass', '---'))} | {sanitize_text(row.get('theme', ''))}</small>"
                "</div>"
                f"<span class='crypto-rank-score {score_cls}'>{_num(row.get('score')):.0f}</span>"
                "</div>"
                f"<div class='crypto-chip {_bias_class(row.get('bias'))}'>{sanitize_text(row.get('bias', 'Neutro'))}</div>"
                "<div class='crypto-rank-grid'>"
                f"<span>24h <strong class='{change_cls}'>{_plain_pct(row.get('change_24h'))}</strong></span>"
                f"<span>Tend. <strong class='{trend_cls}'>{_plain_pct(row.get('trend_80h'))}</strong></span>"
                f"<span>vs BTC <strong class='{rel_cls}'>{_plain_pct(row.get('relative_to_btc_24h'))}</strong></span>"
                f"<span>Funding <strong>{_num(row.get('funding_annual_pct')):.2f}%</strong></span>"
                "</div>"
                "</div>"
            )
        empty = "Sem ranking de lideres agora." if mode == "leader" else "Sem ranking defensivo agora."
        return "".join(cards) or f"<div class='crypto-empty'>{empty}</div>"

    def _operational_group_html(groups):
        specs = [
            ("buy_strength", "Comprar forca", "Tendencia + score forte, sem funding excessivo.", "good"),
            ("alt_vs_btc", "Alts contra BTC", "Ativos batendo Bitcoin em forca relativa.", "good"),
            ("pullback_watch", "Monitorar pullback", "Tendencia viva, mas sem compra perseguida.", "warn"),
            ("avoid_defensive", "Evitar / defensivos", "Baixo score ou perda de forca contra BTC.", "bad"),
            ("leverage_risk", "Risco de alavancagem", "Funding/faixa esticados; cuidado com squeeze.", "warn"),
        ]
        panels = []
        for key, title, subtitle, cls in specs:
            rows = groups.get(key, []) if isinstance(groups, dict) else []
            panels.append(
                f"<div class='crypto-rank-panel crypto-op-panel {cls}'>"
                f"<h5>{sanitize_text(title)}</h5>"
                f"<p>{sanitize_text(subtitle)}</p>"
                f"<div class='crypto-rank-list'>{_ranking_cards_html(rows, key)}</div>"
                "</div>"
            )
        return "".join(panels)

    def _relative_btc_strength(symbols_map):
        btc_asset = symbols_map.get("BTCUSDT") or {}
        btc_price = _num(btc_asset.get("price"), None)
        if not btc_price:
            return [], "Aguardando BTC", "Sem preco de BTC para comparar as alts.", "neutral"

        def _ratio_change(asset, window):
            btc_change = _num(btc_asset.get(window), 0)
            alt_change = _num(asset.get(window), 0)
            btc_factor = 1 + btc_change / 100
            alt_factor = 1 + alt_change / 100
            if alt_factor <= 0:
                return 0.0
            return (btc_factor / alt_factor - 1) * 100

        rows = []
        for alt_symbol in ["ETHUSDT", "SOLUSDT", "AAVEUSDT", "LINKUSDT"]:
            asset = symbols_map.get(alt_symbol) or {}
            alt_price = _num(asset.get("price"), None)
            if not alt_price:
                continue
            ratio = btc_price / alt_price if alt_price else 0
            rel_1h = _num(asset.get("change_pct_1h"), 0) - _num(btc_asset.get("change_pct_1h"), 0)
            rel_24h = _num(asset.get("change_pct_24h"), 0) - _num(btc_asset.get("change_pct_24h"), 0)
            rel_7d = _num(asset.get("change_pct_7d"), 0) - _num(btc_asset.get("change_pct_7d"), 0)
            weighted_rel = rel_1h * 0.25 + rel_24h * 0.45 + rel_7d * 0.30
            score = max(0, min(100, 50 + weighted_rel * 3.0))
            ratio_24h = _ratio_change(asset, "change_pct_24h")
            if score >= 57:
                status, cls, winner = "ALT > BTC", "good", alt_symbol.replace("USDT", "")
            elif score <= 43:
                status, cls, winner = "BTC > ALT", "bad", "BTC"
            else:
                status, cls, winner = "Neutro", "neutral", "Misto"
            rows.append({
                "asset": alt_symbol.replace("USDT", ""),
                "ratio": ratio,
                "score": score,
                "status": status,
                "cls": cls,
                "winner": winner,
                "rel_1h": rel_1h,
                "rel_24h": rel_24h,
                "rel_7d": rel_7d,
                "ratio_24h": ratio_24h,
            })
        rows.sort(key=lambda row: row["score"], reverse=True)
        alt_wins = sum(1 for row in rows if row["score"] >= 57)
        btc_wins = sum(1 for row in rows if row["score"] <= 43)
        if alt_wins >= 3:
            title, text, cls = "Alts ganhando do BTC", "Rotacao pro-risco: alts monitoradas batem BTC em forca relativa.", "good"
        elif btc_wins >= 3:
            title, text, cls = "BTC dominante", "Fluxo defensivo dentro de cripto: BTC performa melhor que as alts monitoradas.", "bad"
        elif rows:
            title, text, cls = "Rotacao seletiva", "Forca mista: escolher apenas alts que batem BTC no ranking.", "warn"
        else:
            title, text, cls = "Aguardando alts", "Sem dados suficientes para comparar BTC contra ETH, SOL, AAVE e LINK.", "neutral"
        return rows, title, text, cls

    def _btc_strength_html(rows, title, text, cls):
        logo_meta = {
            "ETH": ("#627EEA", "ETH"),
            "SOL": ("#14F195", "SOL"),
            "AAVE": ("#B6509E", "AAVE"),
            "LINK": ("#2A5ADA", "LINK"),
        }
        if not rows:
            table = "<div class='crypto-empty'>Sem dados suficientes para forca BTC/Alts agora.</div>"
            leader = "---"
            weakest = "---"
        else:
            leader = rows[0]["asset"]
            weakest = rows[-1]["asset"]
            body = []
            for row in rows:
                rel_cls = "pos" if row["rel_24h"] >= 0 else "neg"
                ratio_cls = "neg" if row["ratio_24h"] >= 0 else "pos"
                logo_color, logo_text = logo_meta.get(row["asset"], ("#60A5FA", row["asset"][:4]))
                score_width = max(0, min(100, row["score"]))
                score_cls = sanitize_text(row["cls"])
                body.append(
                    f"<div class='crypto-btc-strength-token {score_cls}'>"
                    "<div class='crypto-btc-token-head'>"
                    f"<span class='crypto-token-logo' style='background:linear-gradient(135deg,{logo_color},#0B1220);'>{sanitize_text(logo_text)}</span>"
                    "<div>"
                    f"<b>{sanitize_text(row['asset'])}</b>"
                    f"<small>{sanitize_text(row['status'])}</small>"
                    "</div>"
                    f"<em>{row['score']:.0f}</em>"
                    "</div>"
                    "<div class='crypto-btc-scorebar'>"
                    f"<div class='{score_cls}' style='width:{score_width:.0f}%;'></div>"
                    "</div>"
                    "<div class='crypto-btc-token-grid'>"
                    f"<span>BTC/{sanitize_text(row['asset'])}<b>{row['ratio']:.4f}</b></span>"
                    f"<span>1h<b class='{rel_cls}'>{row['rel_1h']:+.2f}%</b></span>"
                    f"<span>24h<b class='{rel_cls}'>{row['rel_24h']:+.2f}%</b></span>"
                    f"<span>7d<b class='{rel_cls}'>{row['rel_7d']:+.2f}%</b></span>"
                    f"<span>Ratio 24h<b class='{ratio_cls}'>{row['ratio_24h']:+.2f}%</b></span>"
                    "</div>"
                    "</div>"
                )
            table = "".join(body)
        return (
            "<div class='crypto-btc-strength'>"
            f"<div class='crypto-btc-strength-head {sanitize_text(cls)}'>"
            "<div>"
            "<span class='crypto-label'>Forca Bitcoin vs Alts</span>"
            f"<strong>{sanitize_text(title)}</strong>"
            f"<p>{sanitize_text(text)}</p>"
            "</div>"
            "<div class='crypto-btc-strength-kpis'>"
            f"<span>Lider contra BTC <b>{sanitize_text(leader)}</b></span>"
            f"<span>Mais fraca vs BTC <b>{sanitize_text(weakest)}</b></span>"
            "</div>"
            "</div>"
            "<div class='crypto-btc-strength-grid'>"
            f"{table}"
            "</div>"
            "</div>"
        )

    btc = symbols.get("BTCUSDT", {})
    eth = symbols.get("ETHUSDT", {})
    btc_strength_rows, btc_strength_title, btc_strength_text, btc_strength_cls = _relative_btc_strength(symbols)
    btc_strength_html = _btc_strength_html(btc_strength_rows, btc_strength_title, btc_strength_text, btc_strength_cls)
    regime_name = sanitize_text(regime.get("regime", "Neutro"))
    regime_bias = sanitize_text(regime.get("bias", "Neutro"))
    score = _num(regime.get("score"), 50)
    regime_confidence = _num(regime.get("confidence"), 0)
    regime_summary = sanitize_text(regime.get("summary", "Leitura local indisponivel."))
    allocation = regime.get("allocation") if isinstance(regime.get("allocation"), dict) else {}
    allocation_action = sanitize_text(allocation.get("action", "NEUTRO"))
    allocation_bias = sanitize_text(allocation.get("bias", "Aguardar assimetria"))
    allocation_reason = sanitize_text(allocation.get("reason", "sem assimetria clara de ciclo"))
    allocation_risk_note = sanitize_text(allocation.get("risk_note", "sem risco extremo dominante"))
    allocation_condition = sanitize_text(allocation.get("condition", "Aguardar novo sinal de ciclo."))
    allocation_score = _num(allocation.get("score"), 50)
    allocation_crypto_pct = _num(allocation.get("crypto_pct"), 45)
    allocation_usdt_pct = _num(allocation.get("usdt_pct"), 55)
    allocation_btc_pct = _num(allocation.get("btc_pct"), 25)
    allocation_eth_pct = _num(allocation.get("eth_pct"), 10)
    allocation_alts_pct = _num(allocation.get("alts_pct"), 10)
    allocation_action_cls = "good" if "ACUMULAR" in allocation_action else "bad" if "CAIXA" in allocation_action or "REALIZAR" in allocation_action else "warn"
    positive_drivers = [sanitize_text(item) for item in (regime.get("drivers_positive") or [])[:3]]
    negative_drivers = [sanitize_text(item) for item in (regime.get("drivers_negative") or regime.get("alerts") or [])[:3]]
    positive_drivers_html = "".join(f"<li>{item}</li>" for item in positive_drivers) or "<li>Sem driver positivo forte.</li>"
    negative_drivers_html = "".join(f"<li>{item}</li>" for item in negative_drivers) or "<li>Sem alerta critico agora.</li>"
    fng_value = _num((fear_data.get("current") or {}).get("value"), 0)
    fng_label = sanitize_text((fear_data.get("current") or {}).get("classification", "---"))
    fng_gauge_value = max(0, min(100, fng_value))
    fng_bar_width = f"{fng_gauge_value:.0f}%"
    if fng_gauge_value <= 25:
        fng_gauge_cls = "fear"
        fng_gauge_text = "Medo"
    elif fng_gauge_value < 55:
        fng_gauge_cls = "neutral"
        fng_gauge_text = "Neutro"
    elif fng_gauge_value < 75:
        fng_gauge_cls = "greed"
        fng_gauge_text = "Apetite"
    else:
        fng_gauge_cls = "extreme"
        fng_gauge_text = "Ganancia"
    fng_badge_color = {
        "fear": "#FF8A8A",
        "neutral": "#FFCB6B",
        "greed": "#2DFFAA",
        "extreme": "#FF8A8A",
    }.get(fng_gauge_cls, "#CBD5E1")
    global_data = coingecko_data
    market_cap = _num(global_data.get("total_market_cap_usd"))
    volume_24h = _num(global_data.get("total_volume_usd"))
    btc_dom = _num(global_data.get("btc_dominance"))
    eth_dom = _num(global_data.get("eth_dominance"))
    tvl = _num(defillama_data.get("total_tvl_usd"))
    stable_cap = _num(defillama_data.get("stablecoin_market_cap_usd"))
    stablecoin_rows = defillama_data.get("stablecoins") if isinstance(defillama_data, dict) else []
    usdt_cap = 0.0
    for stable in stablecoin_rows or []:
        if not isinstance(stable, dict):
            continue
        stable_symbol = str(stable.get("symbol") or stable.get("gecko_id") or stable.get("name") or "").upper()
        stable_name = str(stable.get("name") or "").upper()
        if stable_symbol == "USDT" or "TETHER" in stable_name:
            usdt_cap = _num((stable.get("circulating") or {}).get("peggedUSD"), 0)
            break
    usdt_dom = (usdt_cap / market_cap * 100) if market_cap and usdt_cap else None
    usdt_flow = update_usdt_dominance_flow(usdt_dom)
    usdt_delta = usdt_flow.get("delta")
    usdt_delta_text = "---" if usdt_delta is None else f"{usdt_delta:+.3f} p.p."
    usdt_high_15d = usdt_flow.get("high_15d")
    usdt_distance_high = usdt_flow.get("distance_from_high")
    usdt_high_15d_text = "---" if usdt_high_15d is None else f"{float(usdt_high_15d):.2f}%"
    usdt_distance_high_text = "---" if usdt_distance_high is None else f"{float(usdt_distance_high):+.3f} p.p."
    mvrv_z = _num(bgeometrics_data.get("mvrv_z_score"), None)
    mvrv_ratio = _num(bgeometrics_data.get("mvrv"), None)
    mvrv_zone, mvrv_cls, mvrv_text = _mvrv_zone(mvrv_z)
    mvrv_status = sanitize_text(bgeometrics.get("status", "---") if isinstance(bgeometrics, dict) else "---")
    mvrv_refresh_key = int(st.session_state.get("crypto_terminal_refresh_key", 0))
    bgeometrics_mvrv_history = load_crypto_mvrv_history(mvrv_refresh_key)
    mvrv_history_data = bgeometrics_mvrv_history.get("data", {}) if isinstance(bgeometrics_mvrv_history, dict) else {}
    mvrv_history_points = mvrv_history_data.get("points") or []
    latest_mvrv_history = mvrv_history_points[-1] if mvrv_history_points else {}
    mvrv_date = sanitize_text(bgeometrics_data.get("date") or latest_mvrv_history.get("date") or "---")
    balanced_payload = load_crypto_balanced_price_history(int(st.session_state.get("crypto_terminal_refresh_key", 0)))
    balanced_data = balanced_payload.get("data", {}) if isinstance(balanced_payload, dict) else {}
    balanced_points = balanced_data.get("points") or []
    balanced_latest = balanced_data.get("latest") or (balanced_points[-1] if balanced_points else {})
    balanced_price = _num(balanced_latest.get("balancedPrice"), None)
    realized_price = _num(bgeometrics_data.get("realized_price"), None)
    if realized_price is None:
        realized_price = _num(latest_mvrv_history.get("realized_price"), None)
    btc_spot_price = _num(btc.get("price"), None)
    balanced_gap = ((btc_spot_price / balanced_price) - 1) * 100 if btc_spot_price and balanced_price else None
    realized_gap = ((btc_spot_price / realized_price) - 1) * 100 if btc_spot_price and realized_price else None
    balanced_date = sanitize_text(balanced_latest.get("date") or "---")
    valuation_warning = " | ".join(str(item) for item in (balanced_payload.get("warnings") or []) if item)
    mayer_multiple = _num(bgeometrics_data.get("mayer_multiple"), None)
    puell_multiple = _num(bgeometrics_data.get("puell_multiple"), None)
    aviv_value = _num(bgeometrics_data.get("aviv"), None)
    onchain_fear = _num(bgeometrics_data.get("fear_greed"), None)
    cycle_score_parts = []
    for metric_key in ("mvrv_z_score", "mvrv", "mayer_multiple", "puell_multiple", "aviv", "fear_greed"):
        _, cls, _ = _onchain_metric_zone(metric_key, bgeometrics_data.get(metric_key))
        if cls == "good":
            cycle_score_parts.append(1)
        elif cls == "bad":
            cycle_score_parts.append(-1)
        elif cls == "warn":
            cycle_score_parts.append(0)
    cycle_score = sum(cycle_score_parts)
    if cycle_score >= 3:
        cycle_regime, cycle_cls, cycle_text = "Acumulacao / saudavel", "good", "Valuation on-chain favorece paciencia compradora e menor risco de euforia."
    elif cycle_score <= -2:
        cycle_regime, cycle_cls, cycle_text = "Risco de ciclo", "bad", "Leitura on-chain exige cautela com beta cripto e alavancagem."
    elif cycle_score <= 0:
        cycle_regime, cycle_cls, cycle_text = "Neutro / aquecendo", "warn", "Ciclo sem capitulacao, mas tambem sem grande desconto agregado."
    else:
        cycle_regime, cycle_cls, cycle_text = "Construtivo", "good", "On-chain ainda construtivo, com risco de ciclo controlado."

    today_brt = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    last_halving = datetime(2024, 4, 20).date()
    next_halving = datetime(2028, 4, 15).date()
    days_since_halving = max(0, (today_brt - last_halving).days)
    days_to_next_halving = max(0, (next_halving - today_brt).days)
    cycle_progress = min(100, max(0, days_since_halving / max(1, (next_halving - last_halving).days) * 100))
    btc_change_24h = _num(btc.get("change_pct_24h"), 0)
    btc_trend_80h = _num(btc.get("trend_80h_pct"), 0)
    stable_dom = (stable_cap / market_cap * 100) if market_cap and stable_cap else None
    macro_liquidity_score = 0
    macro_liquidity_score += 1 if btc_change_24h >= 0 else -1
    macro_liquidity_score += 1 if btc_trend_80h >= 0 else -1
    if stable_dom is not None:
        macro_liquidity_score += -1 if stable_dom > 9 else 1
    if fng_gauge_value >= 75:
        macro_liquidity_score -= 1
    elif fng_gauge_value <= 25:
        macro_liquidity_score -= 1
    elif fng_gauge_value >= 55:
        macro_liquidity_score += 1
    if macro_liquidity_score >= 2:
        macro_liquidity, macro_cls = "Liquidez favoravel", "good"
        macro_text = "Preco e sentimento ainda sustentam apetite por risco cripto."
    elif macro_liquidity_score <= -2:
        macro_liquidity, macro_cls = "Liquidez restritiva", "bad"
        macro_text = "Fluxo curto sugere defesa; evitar alavancagem e compras emocionais."
    else:
        macro_liquidity, macro_cls = "Liquidez neutra", "warn"
        macro_text = "Confirmar com DXY, juros e Nasdaq antes de aumentar risco."

    if mvrv_z is not None and mvrv_z >= 4:
        btc_cycle_phase, btc_cycle_cls = "Distribuicao / euforia", "bad"
        btc_cycle_read = "On-chain em zona quente; foco em protecao de lucro."
    elif mvrv_z is not None and mvrv_z <= 0:
        btc_cycle_phase, btc_cycle_cls = "Capitulacao / acumulacao", "good"
        btc_cycle_read = "Valuation frio; historicamente boa assimetria para longo prazo."
    elif days_since_halving < 180:
        btc_cycle_phase, btc_cycle_cls = "Pos-halving inicial", "neutral"
        btc_cycle_read = "Oferta nova menor, mas ainda precisa de liquidez para tracao."
    elif days_since_halving < 540:
        btc_cycle_phase, btc_cycle_cls = "Expansao de ciclo", "good"
        btc_cycle_read = "Janela historicamente favoravel se liquidez e on-chain confirmarem."
    elif days_since_halving < 900:
        btc_cycle_phase, btc_cycle_cls = "Maturacao / pos-pico", "warn"
        btc_cycle_read = "Ciclo avancado; priorizar confirmacao por MVRV, DXY e fluxo."
    else:
        btc_cycle_phase, btc_cycle_cls = "Late-cycle / pre-halving", "warn"
        btc_cycle_read = "Aproximacao do proximo halving; buscar sinais de acumulacao."

    if btc_cycle_cls == "good" and macro_cls == "good":
        cycle_operational_bias, cycle_operational_cls = "Risk-on seletivo", "good"
    elif btc_cycle_cls == "bad" or macro_cls == "bad":
        cycle_operational_bias, cycle_operational_cls = "Defensivo", "bad"
    else:
        cycle_operational_bias, cycle_operational_cls = "Neutro com confirmacao", "warn"

    st.markdown(
        f"""
        <style>
          .crypto-hero {{display:grid; grid-template-columns:1.15fr .85fr; gap:14px; margin:12px 0 16px;}}
          .crypto-card {{background:#07111F; border:1px solid #1F334A; border-radius:8px; padding:14px; color:#E5E7EB;}}
          .crypto-card, .crypto-kpi, .crypto-asset, .crypto-rot-card, .crypto-class-card, .crypto-rank-card {{box-shadow:0 10px 28px rgba(0,0,0,.18);}}
          .crypto-regime {{border-left:5px solid #22D3EE; background:linear-gradient(135deg,#06101E 0%,#0B1727 58%,#0F2437 100%);}}
          .crypto-label {{display:block; color:#8FB6E8; font-size:.72rem; font-weight:900; text-transform:uppercase; letter-spacing:.02em;}}
          .crypto-regime strong {{display:block; color:#F8FAFC; font-size:2.35rem; line-height:1.05; margin-top:5px;}}
          .crypto-bias {{display:inline-flex; margin-top:9px; padding:5px 9px; border-radius:999px; background:#0B2440; color:#7DD3FC; font-weight:900;}}
          .crypto-regime-top {{display:flex; align-items:flex-start; justify-content:space-between; gap:14px;}}
          .crypto-regime-scorebox {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; min-width:210px;}}
          .crypto-regime-scorebox span {{display:block; background:#08111F; border:1px solid #203047; border-radius:8px; padding:8px; color:#8FA4BD; font-size:.66rem; font-weight:900; text-transform:uppercase;}}
          .crypto-regime-scorebox b {{display:block; color:#F8FAFC; font-size:1.15rem; margin-top:3px;}}
          .crypto-regime-summary {{margin:12px 0 0; color:#CBD5E1; font-weight:850; line-height:1.35;}}
          .crypto-regime-drivers {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin-top:12px;}}
          .crypto-regime-driver {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:10px;}}
          .crypto-regime-driver.good {{border-color:rgba(0,208,132,.30);}}
          .crypto-regime-driver.bad {{border-color:rgba(255,75,75,.35);}}
          .crypto-regime-driver span {{display:block; color:#8FB6E8; font-size:.66rem; font-weight:950; text-transform:uppercase; margin-bottom:6px;}}
          .crypto-regime-driver ul {{margin:0; padding-left:16px; color:#CBD5E1; font-size:.76rem; line-height:1.35; font-weight:760;}}
          .crypto-regime-driver li {{margin-bottom:4px;}}
          .crypto-allocation-card {{margin-top:12px; background:linear-gradient(135deg,#08111F,#050B14); border:1px solid #203047; border-radius:8px; padding:12px;}}
          .crypto-allocation-top {{display:flex; align-items:flex-start; justify-content:space-between; gap:12px;}}
          .crypto-allocation-action {{display:inline-flex; border-radius:999px; padding:6px 10px; font-size:.76rem; font-weight:950; text-transform:uppercase; border:1px solid rgba(148,163,184,.25);}}
          .crypto-allocation-action.good {{background:rgba(0,208,132,.14); color:#2DFFAA; border-color:rgba(0,208,132,.40);}}
          .crypto-allocation-action.warn {{background:rgba(255,176,32,.14); color:#FFCB6B; border-color:rgba(255,176,32,.40);}}
          .crypto-allocation-action.bad {{background:rgba(255,75,75,.14); color:#FF8A8A; border-color:rgba(255,75,75,.40);}}
          .crypto-allocation-card strong {{display:block; color:#F8FAFC; font-size:1.35rem; margin-top:6px;}}
          .crypto-allocation-card p {{margin:8px 0 0; color:#CBD5E1; font-weight:800; line-height:1.35;}}
          .crypto-allocation-score {{text-align:right; color:#8FA4BD; font-size:.66rem; font-weight:900; text-transform:uppercase;}}
          .crypto-allocation-score b {{display:block; color:#F8FAFC; font-size:1.45rem; margin-top:3px;}}
          .crypto-allocation-meter {{height:12px; display:flex; overflow:hidden; border-radius:999px; background:#132338; margin:12px 0 8px; border:1px solid rgba(148,163,184,.18);}}
          .crypto-allocation-meter span {{display:block; height:100%;}}
          .crypto-allocation-meter .btc {{background:#F7931A; width:{allocation_btc_pct:.0f}%;}}
          .crypto-allocation-meter .eth {{background:#627EEA; width:{allocation_eth_pct:.0f}%;}}
          .crypto-allocation-meter .alts {{background:#14F195; width:{allocation_alts_pct:.0f}%;}}
          .crypto-allocation-meter .usdt {{background:#26A17B; width:{allocation_usdt_pct:.0f}%;}}
          .crypto-allocation-split {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:7px;}}
          .crypto-allocation-split span {{background:#07111F; border:1px solid #18283D; border-radius:7px; padding:7px; color:#8FA4BD; font-size:.64rem; font-weight:900; text-transform:uppercase;}}
          .crypto-allocation-split b {{display:block; color:#F8FAFC; font-size:.88rem; margin-top:3px;}}
          .crypto-score {{font-size:2.15rem; color:#FFB020; font-weight:950; text-align:right;}}
          .crypto-risk-card {{display:block;}}
          .crypto-fng-panel {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:12px; min-height:118px;}}
          .crypto-fng-top {{display:flex; align-items:flex-end; justify-content:space-between; gap:10px; margin-top:6px;}}
          .crypto-fng-value {{color:#F8FAFC; font-size:2rem; line-height:1; font-weight:950;}}
          .crypto-fng-badge {{border-radius:999px; padding:4px 9px; font-size:.68rem; font-weight:950; text-transform:uppercase;}}
          .crypto-fng-badge.fear {{color:#FF8A8A; background:rgba(255,75,75,.15); border:1px solid rgba(255,75,75,.35);}}
          .crypto-fng-badge.neutral {{color:#FFCB6B; background:rgba(255,176,32,.14); border:1px solid rgba(255,176,32,.35);}}
          .crypto-fng-badge.greed {{color:#2DFFAA; background:rgba(0,208,132,.14); border:1px solid rgba(0,208,132,.35);}}
          .crypto-fng-badge.extreme {{color:#FF8A8A; background:rgba(255,75,75,.15); border:1px solid rgba(255,75,75,.35);}}
          .crypto-pressure-track {{height:18px; margin-top:14px; border-radius:999px; background:linear-gradient(90deg,#FF4B4B 0%,#FF4B4B 25%,#FFB020 25%,#FFB020 55%,#00D084 55%,#00D084 75%,#FF5D5D 75%,#FF5D5D 100%); padding:3px; box-shadow:inset 0 0 0 1px rgba(255,255,255,.08);}}
          .crypto-pressure-fill {{height:12px; width:{fng_bar_width}; border-radius:999px; background:rgba(248,250,252,.88); box-shadow:0 0 12px rgba(248,250,252,.35);}}
          .crypto-pressure-scale {{display:flex; justify-content:space-between; color:#64748B; font-size:.62rem; font-weight:900; margin-top:6px;}}
          .crypto-grid {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-bottom:16px;}}
          .crypto-kpi {{background:#0B1220; border:1px solid #1E293B; border-radius:8px; padding:12px; min-height:86px;}}
          .crypto-kpi span {{display:block; color:#94A3B8; font-size:.7rem; font-weight:900; text-transform:uppercase;}}
          .crypto-kpi strong {{display:block; color:#F8FAFC; font-size:1.22rem; margin-top:5px;}}
          .crypto-kpi em {{display:block; color:#94A3B8; font-size:.72rem; font-style:normal; margin-top:4px;}}
          .crypto-cycle-dashboard {{display:grid; grid-template-columns:1.1fr .85fr .9fr .9fr .9fr; gap:10px; margin:-2px 0 16px;}}
          .crypto-cycle-box {{background:#07111F; border:1px solid #1F334A; border-radius:8px; padding:13px; min-height:128px;}}
          .crypto-cycle-box.good {{border-left:5px solid #00D084; background:linear-gradient(180deg,rgba(0,208,132,.08),#07111F);}}
          .crypto-cycle-box.warn {{border-left:5px solid #FFB020; background:linear-gradient(180deg,rgba(255,176,32,.08),#07111F);}}
          .crypto-cycle-box.bad {{border-left:5px solid #FF4B4B; background:linear-gradient(180deg,rgba(255,75,75,.09),#07111F);}}
          .crypto-cycle-box.neutral {{border-left:5px solid #60A5FA;}}
          .crypto-cycle-box b {{display:block; color:#F8FAFC; font-size:1.3rem; line-height:1.05; margin-top:5px;}}
          .crypto-cycle-box p {{margin:8px 0 0; color:#CBD5E1; font-weight:800; font-size:.82rem; line-height:1.35;}}
          .crypto-cycle-meter {{height:10px; border-radius:999px; background:#132338; overflow:hidden; margin-top:12px; border:1px solid rgba(148,163,184,.18);}}
          .crypto-cycle-meter div {{height:100%; width:{cycle_progress:.0f}%; background:linear-gradient(90deg,#22D3EE,#FFB020,#FF4B4B); border-radius:999px;}}
          .crypto-cycle-mini {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin-top:10px;}}
          .crypto-cycle-mini span {{display:block; color:#8FA4BD; font-size:.66rem; font-weight:900; text-transform:uppercase;}}
          .crypto-cycle-mini strong {{display:block; color:#F8FAFC; font-size:.9rem;}}
          .crypto-btc-strength {{background:linear-gradient(135deg,#06101E,#0B1727); border:1px solid #28405E; border-radius:8px; padding:12px; margin:-2px 0 16px;}}
          .crypto-btc-strength-head {{display:flex; align-items:flex-start; justify-content:space-between; gap:14px; border-left:5px solid #60A5FA; padding-left:12px; margin-bottom:10px;}}
          .crypto-btc-strength-head.good {{border-left-color:#00D084;}}
          .crypto-btc-strength-head.warn {{border-left-color:#FFB020;}}
          .crypto-btc-strength-head.bad {{border-left-color:#FF4B4B;}}
          .crypto-btc-strength-head strong {{display:block; color:#F8FAFC; font-size:1.55rem; line-height:1.05; margin-top:4px;}}
          .crypto-btc-strength-head p {{margin:7px 0 0; color:#CBD5E1; font-weight:800;}}
          .crypto-btc-strength-kpis {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; min-width:310px;}}
          .crypto-btc-strength-kpis span {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:8px; color:#8FA4BD; font-size:.68rem; font-weight:900; text-transform:uppercase;}}
          .crypto-btc-strength-kpis b {{display:block; color:#F8FAFC; font-size:1.05rem; margin-top:3px;}}
          .crypto-btc-strength-grid {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px;}}
          .crypto-btc-strength-token {{background:radial-gradient(circle at top left,rgba(96,165,250,.16),#08111F 44%,#050B14); border:1px solid #203047; border-radius:8px; padding:11px; min-height:178px;}}
          .crypto-btc-strength-token.good {{border-color:rgba(0,208,132,.45); box-shadow:inset 0 0 0 1px rgba(0,208,132,.08);}}
          .crypto-btc-strength-token.warn {{border-color:rgba(255,176,32,.45); box-shadow:inset 0 0 0 1px rgba(255,176,32,.08);}}
          .crypto-btc-strength-token.bad {{border-color:rgba(255,75,75,.48); box-shadow:inset 0 0 0 1px rgba(255,75,75,.08);}}
          .crypto-btc-token-head {{display:flex; align-items:center; gap:9px;}}
          .crypto-token-logo {{display:flex; align-items:center; justify-content:center; width:38px; height:38px; border-radius:999px; color:#FFFFFF; font-size:.62rem; font-weight:950; border:1px solid rgba(255,255,255,.18); box-shadow:0 0 18px rgba(34,211,238,.18);}}
          .crypto-btc-token-head b {{display:block; color:#F8FAFC; font-size:1.05rem; line-height:1;}}
          .crypto-btc-token-head small {{display:block; color:#8FA4BD; font-size:.66rem; font-weight:900; margin-top:4px; text-transform:uppercase;}}
          .crypto-btc-token-head em {{margin-left:auto; color:#F8FAFC; font-style:normal; font-size:1.45rem; font-weight:950;}}
          .crypto-btc-scorebar {{height:8px; border-radius:999px; background:#132338; overflow:hidden; margin:11px 0; border:1px solid rgba(148,163,184,.18);}}
          .crypto-btc-scorebar div {{height:100%; border-radius:999px;}}
          .crypto-btc-scorebar div.good {{background:linear-gradient(90deg,#0EA5E9,#00D084);}}
          .crypto-btc-scorebar div.warn {{background:linear-gradient(90deg,#64748B,#FFB020);}}
          .crypto-btc-scorebar div.bad {{background:linear-gradient(90deg,#FFB020,#FF4B4B);}}
          .crypto-btc-token-grid {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px;}}
          .crypto-btc-token-grid span {{background:#07111F; border:1px solid #18283D; border-radius:7px; padding:7px; color:#8FA4BD; font-size:.66rem; font-weight:900; text-transform:uppercase;}}
          .crypto-btc-token-grid b {{display:block; color:#F8FAFC; font-size:.82rem; margin-top:3px; text-transform:none;}}
          .crypto-onchain {{display:grid; grid-template-columns:.85fr 1.15fr; gap:12px; margin:-2px 0 16px;}}
          .crypto-onchain-main {{background:linear-gradient(135deg,#07111F,#101728); border:1px solid #28405E; border-left:5px solid #22D3EE; border-radius:8px; padding:13px;}}
          .crypto-onchain-main strong {{display:block; color:#F8FAFC; font-size:2rem; line-height:1; margin-top:5px;}}
          .crypto-onchain-main p {{margin:8px 0 0; color:#CBD5E1; font-weight:800;}}
          .crypto-onchain-grid {{display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:8px;}}
          .crypto-onchain-grid div {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:10px;}}
          .crypto-onchain-grid span {{display:block; color:#94A3B8; font-size:.68rem; font-weight:900; text-transform:uppercase;}}
          .crypto-onchain-grid b {{display:block; color:#F8FAFC; font-size:1rem; margin-top:4px;}}
          .crypto-onchain-cycle {{display:grid; grid-template-columns:.78fr 1.22fr; gap:12px; margin:-6px 0 18px;}}
          .crypto-valuation {{background:#07111F; border:1px solid #203047; border-radius:8px; padding:13px; margin:-5px 0 16px;}}
          .crypto-valuation-head {{display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:10px;}}
          .crypto-valuation-head h3 {{margin:3px 0 0; color:#F8FAFC; font-size:1.05rem;}}
          .crypto-valuation-head small,.crypto-valuation-grid small {{color:#8FA4BD; font-size:.7rem;}}
          .crypto-valuation-grid {{display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:9px;}}
          .crypto-valuation-grid div {{background:#050B14; border:1px solid #203047; border-radius:7px; padding:10px; min-width:0;}}
          .crypto-valuation-grid span {{display:block; color:#94A3B8; font-size:.68rem; font-weight:900; text-transform:uppercase;}}
          .crypto-valuation-grid b {{display:block; color:#F8FAFC; font-size:1.2rem; margin:4px 0;}}
          .crypto-valuation-grid small {{display:block; line-height:1.35;}}
          .crypto-valuation p {{margin:10px 0 0; color:#AAB7C4; font-size:.74rem; line-height:1.4;}}
          .crypto-valuation-warning {{display:block; margin-top:7px; color:#FFCB6B; font-size:.7rem;}}
          .crypto-cycle-card {{background:linear-gradient(135deg,#07111F,#0B1727); border:1px solid #28405E; border-radius:8px; padding:13px;}}
          .crypto-cycle-card.good {{border-left:5px solid #00D084;}}
          .crypto-cycle-card.warn {{border-left:5px solid #FFB020;}}
          .crypto-cycle-card.bad {{border-left:5px solid #FF4B4B;}}
          .crypto-cycle-card strong {{display:block; color:#F8FAFC; font-size:1.45rem; margin-top:5px;}}
          .crypto-cycle-card p {{color:#CBD5E1; font-weight:800; margin:8px 0 0;}}
          .crypto-onchain-heatmap {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px;}}
          .crypto-onchain-tile {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:10px; min-height:96px;}}
          .crypto-onchain-tile.good {{border-color:rgba(0,208,132,.45); background:linear-gradient(180deg,rgba(0,208,132,.10),#08111F);}}
          .crypto-onchain-tile.warn {{border-color:rgba(255,176,32,.45); background:linear-gradient(180deg,rgba(255,176,32,.10),#08111F);}}
          .crypto-onchain-tile.bad {{border-color:rgba(255,75,75,.50); background:linear-gradient(180deg,rgba(255,75,75,.11),#08111F);}}
          .crypto-onchain-tile span {{display:block; color:#94A3B8; font-size:.66rem; font-weight:900; text-transform:uppercase;}}
          .crypto-onchain-tile b {{display:block; color:#F8FAFC; font-size:1.18rem; margin-top:3px;}}
          .crypto-onchain-tile em {{display:inline-flex; margin-top:7px; border-radius:999px; padding:2px 7px; color:#E5E7EB; background:rgba(148,163,184,.12); font-size:.66rem; font-style:normal; font-weight:950; text-transform:uppercase;}}
          .crypto-onchain-tile small {{display:block; color:#AAB7C4; font-size:.68rem; line-height:1.25; margin-top:7px;}}
          .crypto-mvrv-card {{background:#050B14; border:1px solid #1F334A; border-radius:8px; padding:12px; margin:-4px 0 18px;}}
          .crypto-mvrv-head {{display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:8px;}}
          .crypto-mvrv-head b {{display:block; color:#F8FAFC; font-size:1.45rem; line-height:1; margin-top:4px;}}
          .crypto-mvrv-legend {{display:flex; flex-wrap:wrap; gap:6px; justify-content:flex-end;}}
          .crypto-mvrv-legend span {{border-radius:999px; padding:3px 8px; font-size:.68rem; font-weight:900; border:1px solid rgba(148,163,184,.25);}}
          .crypto-mvrv-legend .green {{color:#2DFFAA; background:rgba(0,208,132,.10);}}
          .crypto-mvrv-legend .yellow {{color:#FFCB6B; background:rgba(255,176,32,.10);}}
          .crypto-mvrv-legend .red {{color:#FF8A8A; background:rgba(255,75,75,.10);}}
          .crypto-mvrv-legend .orange {{color:#FDBA74; background:rgba(245,158,11,.12);}}
          .crypto-mvrv-chart {{height:320px; width:100%;}}
          .crypto-assets {{display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; margin-bottom:16px;}}
          .crypto-asset {{background:linear-gradient(180deg,#08111F,#050B14); border:1px solid #203047; border-radius:8px; padding:11px;}}
          .crypto-asset b {{display:block; color:#F8FAFC; font-size:1rem;}}
          .crypto-asset small {{display:block; color:#94A3B8; margin-top:3px;}}
          .crypto-alerts {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:14px 0;}}
          .crypto-alert {{background:#1F1117; border:1px solid #7F1D1D; border-left:4px solid #FF4B4B; border-radius:8px; color:#FECACA; padding:10px 12px; font-weight:800;}}
          .crypto-rotation {{display:grid; grid-template-columns:1.3fr .85fr .85fr; gap:10px; margin:14px 0 16px;}}
          .crypto-rot-card {{background:#07111F; border:1px solid #1F334A; border-radius:8px; padding:12px; color:#E5E7EB;}}
          .crypto-rot-card strong {{display:block; color:#F8FAFC; font-size:1.08rem; margin-top:5px;}}
          .crypto-rot-card p {{margin:7px 0 0; color:#CBD5E1; font-weight:700;}}
          .crypto-class-grid {{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin:10px 0 16px;}}
          .crypto-class-card {{background:#07111F; border:1px solid #1F334A; border-radius:8px; padding:12px; min-height:142px;}}
          .crypto-class-top {{display:flex; align-items:flex-start; justify-content:space-between; gap:10px;}}
          .crypto-class-top b {{color:#F8FAFC; font-size:1rem;}}
          .crypto-chip {{display:inline-flex; width:max-content; border-radius:999px; padding:3px 8px; font-size:.68rem; font-weight:950; text-transform:uppercase;}}
          .crypto-chip.good {{background:rgba(0,208,132,.14); color:#2DFFAA; border:1px solid rgba(0,208,132,.35);}}
          .crypto-chip.bad {{background:rgba(255,75,75,.14); color:#FF8A8A; border:1px solid rgba(255,75,75,.35);}}
          .crypto-chip.warn {{background:rgba(255,176,32,.14); color:#FFCB6B; border:1px solid rgba(255,176,32,.35);}}
          .crypto-chip.neutral {{background:rgba(148,163,184,.13); color:#CBD5E1; border:1px solid rgba(148,163,184,.28);}}
          .crypto-class-score {{font-size:2rem; font-weight:950; margin:10px 0 8px;}}
          .crypto-class-score.good, .crypto-rank-score.good {{color:#00D084;}}
          .crypto-class-score.bad, .crypto-rank-score.bad {{color:#FF5D5D;}}
          .crypto-class-score.warn, .crypto-rank-score.warn {{color:#FFB020;}}
          .crypto-class-metrics, .crypto-rank-grid {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:6px;}}
          .crypto-class-metrics span, .crypto-rank-grid span {{color:#8FA4BD; font-size:.74rem;}}
          .crypto-class-metrics strong, .crypto-rank-grid strong {{color:#F8FAFC;}}
          .crypto-rank-wrap {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin-top:8px;}}
          .crypto-rank-panel {{background:#050B14; border:1px solid #1A2B42; border-radius:8px; padding:12px;}}
          .crypto-op-wrap {{display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; margin-top:8px;}}
          .crypto-op-panel.good {{border-top:3px solid #00D084;}}
          .crypto-op-panel.warn {{border-top:3px solid #FFB020;}}
          .crypto-op-panel.bad {{border-top:3px solid #FF4B4B;}}
          .crypto-rank-panel h5 {{margin:0 0 10px; color:#F8FAFC; font-size:.94rem;}}
          .crypto-rank-panel p {{margin:-4px 0 10px; color:#8FA4BD; font-size:.70rem; line-height:1.3; font-weight:800;}}
          .crypto-rank-list {{display:grid; gap:9px;}}
          .crypto-rank-card {{background:#08111F; border:1px solid #203047; border-radius:8px; padding:10px;}}
          .crypto-rank-head {{display:flex; justify-content:space-between; gap:10px; margin-bottom:7px;}}
          .crypto-rank-head b {{display:block; color:#F8FAFC; font-size:.95rem;}}
          .crypto-rank-head small {{display:block; color:#8FA4BD; margin-top:2px; font-size:.70rem;}}
          .crypto-rank-score {{font-size:1.25rem; font-weight:950;}}
          .crypto-empty {{background:#0B233A; border:1px solid #16466E; color:#7DD3FC; border-radius:8px; padding:12px; font-weight:800;}}
          .crypto-mini-wrap {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin:12px 0 18px;}}
          .crypto-mini-card {{background:#050C16; border:1px solid #1F334A; border-radius:8px; padding:9px;}}
          .crypto-mini-head {{display:flex; gap:8px; align-items:center; color:#E5E7EB; margin-bottom:6px;}}
          .crypto-mini-head b {{font-size:.92rem;}}
          .crypto-mini-head span {{font-size:.78rem; font-weight:900;}}
          .crypto-mini-head em {{margin-left:auto; font-style:normal; background:#132338; color:#93C5FD; border-radius:999px; padding:2px 7px; font-size:.66rem; font-weight:900;}}
          .crypto-mini-chart {{height:210px; width:100%;}}
          .pos {{color:#00D084; font-weight:900;}}
          .neg {{color:#FF5D5D; font-weight:900;}}
          .crypto-drivers li {{margin-bottom:7px;}}
          @media (max-width: 1200px) {{
            .crypto-hero {{grid-template-columns:1fr;}}
            .crypto-regime-top {{display:block;}}
            .crypto-regime-scorebox {{grid-template-columns:1fr 1fr; min-width:0; margin-top:10px;}}
            .crypto-regime-drivers {{grid-template-columns:1fr;}}
            .crypto-allocation-top {{display:block;}}
            .crypto-allocation-score {{text-align:left; margin-top:8px;}}
            .crypto-allocation-split {{grid-template-columns:repeat(2,minmax(0,1fr));}}
            .crypto-grid {{grid-template-columns:repeat(2,minmax(0,1fr));}}
            .crypto-cycle-dashboard {{grid-template-columns:1fr;}}
            .crypto-btc-strength-head {{display:block;}}
            .crypto-btc-strength-kpis {{grid-template-columns:1fr; min-width:0; margin-top:10px;}}
            .crypto-btc-strength-grid {{grid-template-columns:1fr;}}
            .crypto-assets {{grid-template-columns:repeat(2,minmax(0,1fr));}}
            .crypto-onchain {{grid-template-columns:1fr;}}
            .crypto-onchain-grid {{grid-template-columns:1fr;}}
            .crypto-onchain-cycle {{grid-template-columns:1fr;}}
            .crypto-valuation-head {{display:block;}}
            .crypto-valuation-head small {{display:block; margin-top:6px;}}
            .crypto-valuation-grid {{grid-template-columns:1fr;}}
            .crypto-onchain-heatmap {{grid-template-columns:repeat(2,minmax(0,1fr));}}
            .crypto-mvrv-head {{display:block;}}
            .crypto-mvrv-legend {{justify-content:flex-start; margin-top:8px;}}
            .crypto-alerts {{grid-template-columns:1fr;}}
            .crypto-rotation {{grid-template-columns:1fr;}}
            .crypto-class-grid {{grid-template-columns:repeat(2,minmax(0,1fr));}}
            .crypto-rank-wrap {{grid-template-columns:1fr;}}
            .crypto-op-wrap {{grid-template-columns:1fr;}}
            .crypto-mini-wrap {{grid-template-columns:1fr;}}
          }}
        </style>
        <div class="crypto-hero">
          <div class="crypto-card crypto-regime">
            <div class="crypto-regime-top">
              <div>
                <span class="crypto-label">Regime Cripto</span>
                <strong>{regime_name}</strong>
                <div class="crypto-bias">{regime_bias}</div>
              </div>
              <div class="crypto-regime-scorebox">
                <span>Score<b>{score:.0f}/100</b></span>
                <span>Confiança<b>{regime_confidence:.0f}%</b></span>
              </div>
            </div>
            <p class="crypto-regime-summary">{regime_summary}</p>
            <div class="crypto-allocation-card">
              <div class="crypto-allocation-top">
                <div>
                  <span class="crypto-allocation-action {allocation_action_cls}">{allocation_action}</span>
                  <strong>{allocation_bias}</strong>
                  <p><b>Motivo:</b> {allocation_reason}. <b>Risco:</b> {allocation_risk_note}.</p>
                </div>
                <div class="crypto-allocation-score">Score ciclo + momentum<b>{allocation_score:.0f}/100</b></div>
              </div>
              <div class="crypto-allocation-meter"><span class="btc"></span><span class="eth"></span><span class="alts"></span><span class="usdt"></span></div>
              <div class="crypto-allocation-split">
                <span>BTC<b>{allocation_btc_pct:.0f}%</b></span>
                <span>ETH<b>{allocation_eth_pct:.0f}%</b></span>
                <span>Alts<b>{allocation_alts_pct:.0f}%</b></span>
                <span>USDT<b>{allocation_usdt_pct:.0f}%</b></span>
              </div>
              <p><b>Condição de mudança:</b> {allocation_condition}</p>
            </div>
            <div class="crypto-regime-drivers">
              <div class="crypto-regime-driver good"><span>Suportes do regime</span><ul>{positive_drivers_html}</ul></div>
              <div class="crypto-regime-driver bad"><span>Riscos monitorados</span><ul>{negative_drivers_html}</ul></div>
            </div>
          </div>
          <div class="crypto-card crypto-risk-card">
            <span class="crypto-label">Score de risco</span>
            <div class="crypto-score">{score:.0f}/100</div>
            <div style="background:#08111F;border:1px solid #203047;border-radius:8px;padding:12px;min-height:110px;margin-top:12px;">
              <span style="display:block;color:#8FB6E8;font-size:.72rem;font-weight:900;text-transform:uppercase;">Fear & Greed</span>
              <div style="display:flex;align-items:flex-end;justify-content:space-between;gap:10px;margin-top:6px;">
                <div style="color:#F8FAFC;font-size:2rem;line-height:1;font-weight:950;">{fng_gauge_value:.0f}</div>
                <div style="color:{fng_badge_color};background:rgba(148,163,184,.12);border:1px solid {fng_badge_color}55;border-radius:999px;padding:4px 9px;font-size:.68rem;font-weight:950;text-transform:uppercase;">{sanitize_text(fng_label or fng_gauge_text)}</div>
              </div>
              <div style="height:18px;margin-top:14px;border-radius:999px;background:linear-gradient(90deg,#FF4B4B 0%,#FF4B4B 25%,#FFB020 25%,#FFB020 55%,#00D084 55%,#00D084 75%,#FF5D5D 75%,#FF5D5D 100%);padding:3px;box-shadow:inset 0 0 0 1px rgba(255,255,255,.08);">
                <div style="height:12px;width:{fng_bar_width};border-radius:999px;background:#F8FAFC;box-shadow:0 0 12px rgba(248,250,252,.35);"></div>
              </div>
              <div style="display:flex;justify-content:space-between;color:#64748B;font-size:.62rem;font-weight:900;margin-top:6px;"><span>0</span><span>25</span><span>50</span><span>75</span><span>100</span></div>
            </div>
            <div style="display:flex;justify-content:space-between;margin-top:12px;gap:10px;">
              <div><span class="crypto-label">Dominance</span><b>BTC {btc_dom:.2f}%</b><br><small>ETH {eth_dom:.2f}% | USDT {'---' if usdt_dom is None else f'{usdt_dom:.2f}%'}</small></div>
              <div style="text-align:right;"><span class="crypto-label">Fonte</span><b>{sanitize_text(fng_label or fng_gauge_text)}</b><br><small>sentimento</small></div>
            </div>
          </div>
        </div>
        <div class="crypto-cycle-dashboard">
          <div class="crypto-cycle-box {btc_cycle_cls}">
            <span class="crypto-label">Bitcoin 4-Year Cycle</span>
            <b>{sanitize_text(btc_cycle_phase)}</b>
            <p>{sanitize_text(btc_cycle_read)}</p>
            <div class="crypto-cycle-meter"><div></div></div>
            <p style="font-size:.72rem;color:#8FA4BD;margin-top:7px;">Progresso halving: {cycle_progress:.0f}%</p>
          </div>
          <div class="crypto-cycle-box neutral">
            <span class="crypto-label">Calendario do halving</span>
            <b>{days_since_halving} dias</b>
            <p>Desde o halving de 20/04/2024. Proximo estimado: {days_to_next_halving} dias.</p>
            <div class="crypto-cycle-mini">
              <div><span>Ultimo</span><strong>20/04/2024</strong></div>
              <div><span>Prox.</span><strong>Abr/2028</strong></div>
            </div>
          </div>
          <div class="crypto-cycle-box {macro_cls}">
            <span class="crypto-label">Liquidez / macro cripto</span>
            <b>{sanitize_text(macro_liquidity)}</b>
            <p>{sanitize_text(macro_text)}</p>
            <div class="crypto-cycle-mini">
              <div><span>BTC 24h</span><strong>{_plain_pct(btc_change_24h)}</strong></div>
              <div><span>Stables dom.</span><strong>{'---' if stable_dom is None else f'{stable_dom:.1f}%'}</strong></div>
            </div>
          </div>
          <div class="crypto-cycle-box {cycle_operational_cls}">
            <span class="crypto-label">Vies operacional</span>
            <b>{sanitize_text(cycle_operational_bias)}</b>
            <p>Combina ciclo, on-chain e fluxo curto. Use como filtro de contexto, nao como gatilho isolado.</p>
            <div class="crypto-cycle-mini">
              <div><span>MVRV Z</span><strong>{'---' if mvrv_z is None else f'{mvrv_z:.2f}'}</strong></div>
              <div><span>F&G</span><strong>{fng_gauge_value:.0f}</strong></div>
            </div>
          </div>
          <div class="crypto-cycle-box {sanitize_text(usdt_flow.get('cls', 'neutral'))}">
            <span class="crypto-label">Fluxo USDT</span>
            <b>{sanitize_text(usdt_flow.get('status', 'Monitorando'))}</b>
            <p>{sanitize_text(usdt_flow.get('text', 'Aguardando leitura.'))}</p>
            <div class="crypto-cycle-mini">
              <div><span>USDT dom.</span><strong>{'---' if usdt_dom is None else f'{usdt_dom:.2f}%'}</strong></div>
              <div><span>Delta</span><strong>{sanitize_text(usdt_delta_text)}</strong></div>
              <div><span>Max 15d</span><strong>{sanitize_text(usdt_high_15d_text)}</strong></div>
              <div><span>Dist. max</span><strong>{sanitize_text(usdt_distance_high_text)}</strong></div>
            </div>
          </div>
        </div>
        {btc_strength_html}
        <div class="crypto-grid">
          <div class="crypto-kpi"><span>BTC</span><strong>{_money(btc.get("price"), 2)}</strong><em>24h {_pct(btc.get("change_pct_24h"))}</em></div>
          <div class="crypto-kpi"><span>ETH</span><strong>{_money(eth.get("price"), 2)}</strong><em>24h {_pct(eth.get("change_pct_24h"))}</em></div>
          <div class="crypto-kpi"><span>Market Cap</span><strong>{_money(market_cap, 2)}</strong><em>Volume 24h {_money(volume_24h, 2)}</em></div>
          <div class="crypto-kpi"><span>DeFi + Stablecoins</span><strong>TVL {_money(tvl, 2)}</strong><em>Stables {_money(stable_cap, 2)}</em></div>
        </div>
        <div class="crypto-onchain">
          <div class="crypto-onchain-main">
            <span class="crypto-label">Bitcoin On-chain | MVRV Z-Score</span>
            <strong>{'---' if mvrv_z is None else f'{mvrv_z:.2f}'}</strong>
            <span class="crypto-chip {mvrv_cls}">{sanitize_text(mvrv_zone)}</span>
            <p>{sanitize_text(mvrv_text)}</p>
          </div>
          <div class="crypto-onchain-grid">
            <div><span>MVRV</span><b>{'---' if mvrv_ratio is None else f'{mvrv_ratio:.2f}x'}</b></div>
            <div><span>Mayer / Puell</span><b>{'---' if mayer_multiple is None else f'{mayer_multiple:.2f}x'} / {'---' if puell_multiple is None else f'{puell_multiple:.2f}'}</b></div>
            <div><span>AVIV / F&G</span><b>{'---' if aviv_value is None else f'{aviv_value:.2f}'} / {'---' if onchain_fear is None else f'{onchain_fear:.0f}'}</b></div>
            <div><span>Data on-chain</span><b>{mvrv_date}</b></div>
            <div><span>Fonte</span><b>BGeometrics · {mvrv_status}</b></div>
          </div>
        </div>
        <section class="crypto-valuation">
          <div class="crypto-valuation-head">
            <div><span class="crypto-label">Valuation on-chain do Bitcoin</span><h3>Referências de custo e ciclo</h3></div>
            <small>Dados diários · BGeometrics · Balanced atualizado em {balanced_date}</small>
          </div>
          <div class="crypto-valuation-grid">
            <div><span>BTC spot</span><b>{'---' if btc_spot_price is None else f'US$ {btc_spot_price:,.0f}'}</b><small>Binance · cotação de mercado</small></div>
            <div><span>Realized Price</span><b>{'---' if realized_price is None else f'US$ {realized_price:,.0f}'}</b><small>{'---' if realized_gap is None else f'BTC {realized_gap:+.1f}% vs. realizado'} · data {mvrv_date}</small></div>
            <div><span>Balanced Price</span><b>{'---' if balanced_price is None else f'US$ {balanced_price:,.0f}'}</b><small>{'---' if balanced_gap is None else f'BTC {balanced_gap:+.1f}% vs. balanced'} · data {balanced_date}</small></div>
          </div>
          <p>Realized Price representa a base média de custo estimada das moedas em circulação; Balanced Price é uma métrica de ciclo de longo prazo. São referências históricas, não suportes garantidos nem sinais de entrada.</p>
          {f'<small class="crypto-valuation-warning">{sanitize_text(valuation_warning)}</small>' if valuation_warning else ''}
        </section>
        <div class="crypto-onchain-cycle">
          <div class="crypto-cycle-card {cycle_cls}">
            <span class="crypto-label">Regime on-chain BTC</span>
            <strong>{sanitize_text(cycle_regime)}</strong>
            <p>{sanitize_text(cycle_text)}</p>
          </div>
          <div class="crypto-onchain-heatmap">
            {_onchain_heatmap_html(bgeometrics_data)}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    _render_crypto_mvrv_chart(mvrv_history_points, balanced_points)
    bgeometrics_rainbow = load_crypto_rainbow_chart(mvrv_refresh_key)
    rainbow_data = bgeometrics_rainbow.get("data", {}) if isinstance(bgeometrics_rainbow, dict) else {}
    _render_crypto_rainbow_chart(rainbow_data.get("points") or [])
    _render_crypto_mvrv_pricing_bands_chart(mvrv_history_data.get("points") or [])

    st.markdown("#### Majors e Altcoins")
    top_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "LINKUSDT", "AAVEUSDT", "AVAXUSDT", "SUIUSDT"]
    asset_cards = []
    for sym in top_symbols:
        item = symbols.get(sym, {})
        if not item:
            continue
        asset_cards.append(
            "<div class='crypto-asset'>"
            f"<b>{sanitize_text(sym.replace('USDT', ''))}</b>"
            f"<small>{_money(item.get('price'), 4)} | 24h {_pct(item.get('change_pct_24h'))}</small>"
            f"<small>Vol {_money(item.get('quote_volume'), 1)} | Funding {_num(item.get('funding_rate')) * 100:+.4f}%</small>"
            f"<small>Range 24h: {_money(item.get('low_24h'), 4)} - {_money(item.get('high_24h'), 4)}</small>"
            "</div>"
        )
    cards_html = "".join(asset_cards) or '<div class="crypto-card">Sem dados de ativos agora.</div>'
    st.markdown(f"<div class='crypto-assets'>{cards_html}</div>", unsafe_allow_html=True)

    rotation = operational.get("rotation", {}) if isinstance(operational, dict) else {}
    leader_class = rotation.get("leader_class", {}) if isinstance(rotation, dict) else {}
    weakest_class = rotation.get("weakest_class", {}) if isinstance(rotation, dict) else {}
    st.markdown("#### Regime por subclasse")
    st.markdown(
        "<div class='crypto-rotation'>"
        "<div class='crypto-rot-card'>"
        "<span class='crypto-label'>Leitura IA local</span>"
        f"<strong>{sanitize_text(rotation.get('flow', 'Fluxo indefinido'))}</strong>"
        f"<p>{sanitize_text(rotation.get('ai_summary', 'Sem leitura suficiente agora.'))}</p>"
        "</div>"
        "<div class='crypto-rot-card'>"
        "<span class='crypto-label'>Classe lider</span>"
        f"<strong>{sanitize_text(leader_class.get('classe', '---'))}</strong>"
        f"<p>Score {leader_class.get('score', '---')} | Lider {sanitize_text(leader_class.get('lider', '---'))}</p>"
        "</div>"
        "<div class='crypto-rot-card'>"
        "<span class='crypto-label'>Classe mais fraca</span>"
        f"<strong>{sanitize_text(weakest_class.get('classe', '---'))}</strong>"
        f"<p>Score {weakest_class.get('score', '---')} | Lider {sanitize_text(weakest_class.get('lider', '---'))}</p>"
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )
    classes = rotation.get("classes", []) if isinstance(rotation, dict) else []
    if classes:
        st.markdown(f"<div class='crypto-class-grid'>{_rotation_cards_html(classes)}</div>", unsafe_allow_html=True)
    else:
        st.info("Sem dados suficientes para rotacao por subclasse agora.")

    st.markdown("#### Alertas e ranking operacional")
    alerts = operational.get("alerts", []) if isinstance(operational, dict) else []
    if alerts:
        st.markdown(
            "<div class='crypto-alerts'>" + "".join(f"<div class='crypto-alert'>{sanitize_text(item)}</div>" for item in alerts[:6]) + "</div>",
            unsafe_allow_html=True,
        )
    else:
        st.success("Sem alertas criticos de alavancagem, faixa extrema ou volatilidade agora.")

    operational_groups = operational.get("operational_groups", {}) if isinstance(operational, dict) else {}
    leaders = operational.get("leaders", []) if isinstance(operational, dict) else []
    laggards = operational.get("laggards", []) if isinstance(operational, dict) else []
    if operational_groups:
        ranking_html = f"<div class='crypto-op-wrap'>{_operational_group_html(operational_groups)}</div>"
    else:
        ranking_html = (
            "<div class='crypto-rank-wrap'>"
            "<div class='crypto-rank-panel'><h5>Lideres de risco</h5>"
            f"<div class='crypto-rank-list'>{_ranking_cards_html(leaders, 'leader')}</div></div>"
            "<div class='crypto-rank-panel'><h5>Mais fracos / defensivos</h5>"
            f"<div class='crypto-rank-list'>{_ranking_cards_html(laggards, 'laggard')}</div></div>"
            "</div>"
        )
    st.markdown(
        ranking_html,
        unsafe_allow_html=True,
    )

    st.markdown("#### Mini graficos intraday")
    chart_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
    chart_html = []
    for idx, sym in enumerate(chart_symbols):
        item = symbols.get(sym, {})
        if item:
            chart_html.append(_crypto_mini_chart_html(sym, item, f"{idx}-{refresh_key}"))
    if chart_html:
        components.html(
            "<script src='https://unpkg.com/lightweight-charts/dist/lightweight-charts.standalone.production.js'></script>"
            "<style>body{margin:0;background:transparent;font-family:Inter,Segoe UI,Arial,sans-serif;}.crypto-mini-wrap{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.crypto-mini-card{background:#050C16;border:1px solid #1F334A;border-radius:8px;padding:9px}.crypto-mini-head{display:flex;gap:8px;align-items:center;color:#E5E7EB;margin-bottom:6px}.crypto-mini-head b{font-size:.92rem}.crypto-mini-head span{font-size:.78rem;font-weight:900}.crypto-mini-head em{margin-left:auto;font-style:normal;background:#132338;color:#93C5FD;border-radius:999px;padding:2px 7px;font-size:.66rem;font-weight:900}.crypto-mini-chart{height:210px;width:100%}.pos{color:#00D084}.neg{color:#FF5D5D}@media(max-width:900px){.crypto-mini-wrap{grid-template-columns:1fr}}</style>"
            f"<div class='crypto-mini-wrap'>{''.join(chart_html)}</div>",
            height=470,
        )
    else:
        st.info("Sem candles suficientes para os mini graficos.")

    st.markdown("#### Drivers do regime")
    drivers = []
    if isinstance(regime, dict):
        drivers = list(regime.get("drivers_positive", []) or []) + list(regime.get("drivers_negative", []) or [])
    if drivers:
        st.markdown("<ul class='crypto-drivers'>" + "".join(f"<li>{sanitize_text(driver)}</li>" for driver in drivers[:10]) + "</ul>", unsafe_allow_html=True)
    else:
        st.info("Sem drivers suficientes para o regime agora.")

    with st.expander("Detalhes tecnicos das fontes cripto", expanded=False):
        c_left, c_right = st.columns([1, 1])
        with c_left:
            st.markdown("#### Scores por bloco")
            score_rows = regime.get("scores", {}) if isinstance(regime, dict) else {}
            if score_rows:
                st.dataframe(
                    pd.DataFrame([{"Bloco": key, "Score": value} for key, value in score_rows.items()]),
                    hide_index=True,
                    use_container_width=True,
                    height=260,
                )
        with c_right:
            st.markdown("#### Saude das fontes cripto")
            raw_health = get_source_health()
            health_iter = raw_health.values() if isinstance(raw_health, dict) else raw_health
            health_rows = []
            for item in health_iter or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("name", "")).lower().startswith("crypto"):
                    health_rows.append(item)
            if health_rows:
                st.dataframe(pd.DataFrame(health_rows), hide_index=True, use_container_width=True, height=260)
            else:
                st.info("Sem telemetria de fontes cripto registrada ainda.")

        c1, c2 = st.columns([1, 1])
        with c1:
            st.markdown("#### Top chains por TVL")
            chains = defillama_data.get("top_chains", []) if isinstance(defillama_data, dict) else []
            if chains:
                df_chains = pd.DataFrame(chains[:15])
                cols = [col for col in ["name", "symbol", "tvl", "change_1d", "change_7d"] if col in df_chains.columns]
                st.dataframe(df_chains[cols], hide_index=True, use_container_width=True, height=430)
            else:
                st.info("DefiLlama sem dados de chains agora.")
        with c2:
            st.markdown("#### Top mercado CoinGecko")
            markets = coingecko_data.get("markets", []) if isinstance(coingecko_data, dict) else []
            if markets:
                df_markets = pd.DataFrame(markets[:15])
                cols = [col for col in ["symbol", "name", "current_price", "price_change_percentage_24h", "market_cap", "total_volume"] if col in df_markets.columns]
                st.dataframe(df_markets[cols], hide_index=True, use_container_width=True, height=430)
            else:
                st.info("CoinGecko sem dados de mercado agora.")


@st.cache_data(ttl=240, show_spinner=False)
def get_market_moving_events_cached(refresh_nonce: int = 0):
    news_items, _sources, _warnings, _loaded_at = load_bloomberg_news_feed(refresh_nonce)
    calendar_events = get_calendar_data() or []
    from execution.market_moving import build_market_moving_events

    return build_market_moving_events(news_items, calendar_events=calendar_events, max_events=8)


def _market_moving_chart_html(chart: dict, uid: str) -> str:
    candles = chart.get("candles", [])
    metrics = chart.get("metrics", {})
    event_time = chart.get("event_time")
    marker_time = chart.get("marker_time") or event_time
    marker_label = html.escape(str(chart.get("marker_label") or "NEWS"))
    timeframe = html.escape(str(chart.get("timeframe") or "5m"))
    title = html.escape(str(chart.get("label") or chart.get("symbol") or "Ativo"))
    symbol = html.escape(str(chart.get("symbol") or ""))
    source = html.escape(str(chart.get("source") or ""))
    payload = json.dumps({
        "candles": candles,
        "eventTime": event_time,
        "markerTime": marker_time,
        "markerLabel": marker_label,
        "visibleStart": (marker_time - 30 * 60) if marker_time else None,
        "visibleEnd": candles[-1]["time"] if candles else None,
    }, ensure_ascii=False)
    metric_html = " ".join(
        f"<span>{label}: <b class='{('pos' if (value or 0) >= 0 else 'neg')}'>{value:+.2f}%</b></span>"
        for label, value in [
            ("5m", metrics.get("ret_5m")),
            ("15m", metrics.get("ret_15m")),
            ("30m", metrics.get("ret_30m")),
        ]
        if isinstance(value, (int, float))
    )
    if not metric_html:
        metric_html = "<span>Sem candle suficiente para medir reação.</span>"
    return f"""
    <div class="mm-chart-card">
      <div class="mm-chart-title"><span>{symbol}</span>{title}{f"<small>{source}</small>" if source else ""}<em>{timeframe}</em></div>
      <div id="mm-chart-{uid}" class="mm-chart"><div id="mm-event-{uid}" class="mm-event-marker"><div class="mm-event-ring"></div><div class="mm-event-label">{marker_label}</div></div></div>
      <div class="mm-metrics">{metric_html}</div>
    </div>
    <script>
    (function() {{
      const payload = {payload};
      const root = document.getElementById("mm-chart-{uid}");
      if (!root || !window.LightweightCharts || !payload.candles || !payload.candles.length) return;
      const chart = LightweightCharts.createChart(root, {{
        layout: {{ background: {{ color: "#030712" }}, textColor: "#D1D5DB" }},
        grid: {{ vertLines: {{ color: "rgba(148,163,184,.12)" }}, horzLines: {{ color: "rgba(148,163,184,.12)" }} }},
        rightPriceScale: {{ borderColor: "rgba(148,163,184,.20)" }},
        timeScale: {{ borderColor: "rgba(148,163,184,.20)", timeVisible: true, secondsVisible: false, rightOffset: 8, barSpacing: 7 }},
        handleScroll: {{ mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false }},
        handleScale: {{ axisPressedMouseMove: true, mouseWheel: true, pinch: true }},
        crosshair: {{ mode: 1 }},
      }});
      let series;
      if (chart.addSeries && LightweightCharts.CandlestickSeries) {{
        series = chart.addSeries(LightweightCharts.CandlestickSeries, {{
          upColor: "#00C896", downColor: "#FF3B30", borderVisible: false,
          wickUpColor: "#00C896", wickDownColor: "#FF3B30"
        }});
      }} else {{
        series = chart.addCandlestickSeries({{
          upColor: "#00C896", downColor: "#FF3B30", borderVisible: false,
          wickUpColor: "#00C896", wickDownColor: "#FF3B30"
        }});
      }}
      series.setData(payload.candles);
      const markerTime = payload.markerTime || payload.eventTime;
      function pickEventCandle(candles, eventTime) {{
        if (!candles || !candles.length || !eventTime) return null;
        const containing = candles.find(function(candle, idx) {{
          const next = candles[idx + 1];
          const end = next ? next.time : candle.time + 300;
          return candle.time <= eventTime && eventTime < end;
        }});
        if (containing) return containing;
        return candles.reduce((best, candle) => {{
          if (!best) return candle;
          return Math.abs(candle.time - eventTime) < Math.abs(best.time - eventTime) ? candle : best;
        }}, null);
      }}
      const eventCandle = pickEventCandle(payload.candles, markerTime);
      if (eventCandle && series.setMarkers) {{
        series.setMarkers([{{
          time: eventCandle.time, position: "aboveBar", color: "#22D3EE",
          shape: "circle", text: payload.markerLabel || "EVENTO"
        }}]);
      }}
      function positionEventMarker() {{
        if (!eventCandle) return;
        const marker = document.getElementById("mm-event-{uid}");
        if (!marker) return;
        const x = chart.timeScale().timeToCoordinate(eventCandle.time);
        const y = series.priceToCoordinate(eventCandle.high);
        if (x == null || y == null) {{
          marker.style.display = "none";
          return;
        }}
        marker.style.display = "block";
        marker.style.left = Math.max(12, Math.min(root.clientWidth - 62, x - 31)) + "px";
        marker.style.top = Math.max(6, y - 44) + "px";
      }}
      chart.timeScale().subscribeVisibleTimeRangeChange(positionEventMarker);
      if (payload.visibleStart && payload.visibleEnd && chart.timeScale().setVisibleRange) {{
        chart.timeScale().setVisibleRange({{ from: payload.visibleStart, to: payload.visibleEnd }});
      }} else {{
        chart.timeScale().fitContent();
      }}
      positionEventMarker();
      new ResizeObserver(function() {{
        chart.applyOptions({{ width: root.clientWidth }});
        setTimeout(positionEventMarker, 50);
      }}).observe(root);
    }})();
    </script>
    """


def pagina_market_moving():
    """Pagina Market Moving: noticias relevantes e reacao nos ativos."""
    st.title("Market Moving")
    st.caption("Notícias de alta relevância com marcação do horário no gráfico e reação intraday pós-evento.")

    c1, c2 = st.columns([1, 4])
    with c1:
        if st.button("Atualizar eventos", type="primary", use_container_width=True, key="market_moving_refresh"):
            st.session_state["market_moving_refresh_nonce"] = st.session_state.get("market_moving_refresh_nonce", 0) + 1
            get_market_moving_events_cached.clear()
    nonce = int(st.session_state.get("market_moving_refresh_nonce", 0))

    with st.spinner("Mapeando notícias e reação nos ativos..."):
        events = get_market_moving_events_cached(nonce)

    market_moving_css = """
        <style>
          body {margin:0; background:transparent; font-family:"Inter","Segoe UI",Arial,sans-serif;}
          .mm-card {background:#B80000; border:1px solid rgba(255,255,255,.20); border-radius:8px; padding:14px 14px 10px; margin:0 0 16px; color:#fff;}
          .mm-head {display:grid; grid-template-columns:28px 1fr; gap:10px; align-items:start;}
          .mm-dot {width:22px; height:22px; border:3px solid #22D3EE; border-radius:999px; margin-top:3px; box-shadow:0 0 18px rgba(34,211,238,.75);}
          .mm-title {font-size:1rem; font-weight:900; line-height:1.25;}
          .mm-sub {color:#FECACA; font-size:.74rem; font-weight:800; margin-top:5px;}
          .mm-tags {display:flex; flex-wrap:wrap; gap:6px; margin:9px 0 10px 38px;}
          .mm-tag {background:rgba(17,24,39,.55); color:#FECACA; border:1px solid rgba(255,255,255,.14); border-radius:999px; padding:3px 8px; font-size:.68rem; font-weight:900;}
          .mm-grid {display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin-left:38px;}
          .mm-chart-card {background:#020617; border:1px solid rgba(255,255,255,.15); border-radius:6px; padding:8px; min-width:0;}
          .mm-chart-title {display:flex; gap:7px; align-items:center; color:#E5E7EB; font-size:.82rem; font-weight:900; margin-bottom:5px;}
          .mm-chart-title span {background:#111827; border-radius:999px; padding:2px 6px; color:#BFDBFE; font-size:.68rem;}
          .mm-chart-title small {color:#93C5FD; font-size:.58rem; font-weight:900; text-transform:uppercase; opacity:.88;}
          .mm-chart-title em {margin-left:auto; font-style:normal; background:#22D3EE; color:#00111A; border-radius:999px; padding:2px 7px; font-size:.62rem; font-weight:950;}
          .mm-chart {height:260px; width:100%; position:relative; overflow:hidden;}
          .mm-event-marker {display:none; position:absolute; z-index:9; width:62px; text-align:center; pointer-events:none; filter:drop-shadow(0 0 14px rgba(34,211,238,.95));}
          .mm-event-ring {width:48px; height:48px; margin:0 auto; border:5px solid #22D3EE; border-radius:999px; background:rgba(34,211,238,.12); box-shadow:0 0 0 7px rgba(34,211,238,.16), 0 0 24px rgba(34,211,238,.95);}
          .mm-event-label {display:inline-block; margin-top:3px; padding:3px 7px; border-radius:999px; background:#22D3EE; color:#00111A; font-size:.62rem; font-weight:950; letter-spacing:.04em;}
          .mm-metrics {display:flex; flex-wrap:wrap; gap:8px; margin-top:6px; color:#CBD5E1; font-size:.70rem; font-weight:800;}
          .mm-metrics .pos {color:#00FFA3;} .mm-metrics .neg {color:#FFB4A8;}
          @media(max-width:1100px){.mm-grid{grid-template-columns:1fr; margin-left:0}.mm-tags{margin-left:0}.mm-chart{height:300px}}
        </style>
    """

    if not events:
        st.info("Sem notícias de alto impacto com candles disponíveis no momento.")
        return

    ready_events = [event for event in events if event.get("charts")]
    pending_events = [event for event in events if not event.get("charts")]
    if pending_events:
        st.info(
            f"{len(pending_events)} evento(s) de alto impacto aguardando abertura/candle dos ativos mapeados. "
            "Eles aparecerão automaticamente quando houver candle pós-evento."
        )
    if not ready_events:
        st.warning("Nenhum evento com candle pós-notícia disponível agora. Atualize após a abertura do mercado dos ativos mapeados.")
        return

    for event_idx, event in enumerate(ready_events):
        title = html.escape(str(event.get("title") or "---"))
        source = html.escape(str(event.get("source") or ""))
        impact = html.escape(str(event.get("impact") or "ALTO IMPACTO"))
        event_dt = html.escape(str(event.get("event_dt") or ""))
        tags = event.get("tags") or ["Macro"]
        charts = event.get("charts") or []
        tags_html = "".join(f"<span class='mm-tag'>{html.escape(str(tag))}</span>" for tag in [impact, *tags])
        charts_html = "".join(_market_moving_chart_html(chart, f"{event_idx}-{chart_idx}") for chart_idx, chart in enumerate(charts))
        card_html = f"""
        {market_moving_css}
        <script src="https://unpkg.com/lightweight-charts/dist/lightweight-charts.standalone.production.js"></script>
        <div class="mm-card">
          <div class="mm-head">
            <div class="mm-dot"></div>
            <div>
              <div class="mm-title">{title}</div>
              <div class="mm-sub">{event_dt} | {source}</div>
            </div>
          </div>
          <div class="mm-tags">{tags_html}</div>
          <div class="mm-grid">{charts_html}</div>
        </div>
        """
        card_html = "".join(line.strip() for line in card_html.splitlines())
        components.html(card_html, height=420 if charts else 190, scrolling=False)


def pagina_graficos():
    """Página com integração TradingView Advanced Chart."""
    st.markdown("### 📊 Gráficos Avançados TradingView")
    from lightweight_chart_component import render_lightweight_chart_html

    st.markdown("#### Gráfico próprio - Lightweight Charts")
    st.caption("Candles OHLCV, volume, VWAP diária, bandas, médias móveis, oscilador e atualização via Binance WebSocket.")
    chart_col_1, chart_col_2 = st.columns(2)
    with chart_col_1:
        st.markdown("##### Motor de reversao")
        components.html(
            render_lightweight_chart_html(signal_mode="reversal", chart_title="Motor de reversao", instance_id="reversal_main"),
            height=1120,
            scrolling=True,
        )
    with chart_col_2:
        st.markdown("##### Motor de reversao - copia")
        components.html(
            render_lightweight_chart_html(signal_mode="reversal", chart_title="Motor de reversao - copia", instance_id="reversal_copy"),
            height=1120,
            scrolling=True,
        )
    
def pagina_correlacao():
    """Página dedicada ao estudo de correlação unificada com visibilidade aprimorada."""
    st.markdown("### ⚖️ Painel de Correlação Macro")
    
    # Controles Gerais
    c1, c2, c3 = st.columns([1, 1, 2])
    with c1:
        interval = st.selectbox("Intervalo", ["5", "15", "60", "D", "W"], index=3)
    with c2:
        theme = st.selectbox("Tema", ["dark", "light"], index=0)
    with c3:
        c_height = st.slider("Altura do Gráfico", 400, 1200, 800, 50)

    # Legenda customizada com cores sugeridas para o usuário ajustar no widget
    st.info("💡 Dica: Nos gráficos abaixo, você pode clicar em cada ativo na legenda (canto superior esquerdo) para ajustar a cor e a espessura da linha para melhor visibilidade.")

    macro_col, commodities_col = st.columns(2)
    with macro_col:
        st.markdown("#### 📊 Correlação Macro (USA500, VIX, DXY, US10Y, US30Y)")
        macro_height = max(400, int(c_height * 0.75))
        tv_html = f"""
        <div class="tradingview-widget-container" style="height: {macro_height}px; width: 100%;">
          <div id="tradingview_unified_v2" style="height: 100%; width: 100%;"></div>
          <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
          <script type="text/javascript">
          new TradingView.widget(
          {{
            "autosize": true,
            "symbol": "USA500",
            "interval": "1",
            "timezone": "America/Sao_Paulo",
            "theme": "{theme}",
            "style": "2",
            "locale": "br",
            "toolbar_bg": "#f1f3f6",
            "enable_publishing": false,
            "hide_top_toolbar": false,
            "hide_side_toolbar": true,
            "allow_symbol_change": true,
            "save_image": true,
            "details": false,
            "hotlist": false,
            "calendar": false,
            "hide_volume": true,
            "container_id": "tradingview_unified_v2",
            "overrides": {{
                "mainSeriesProperties.lineStyle.color": "#FF00FF",
                "mainSeriesProperties.lineStyle.linewidth": 3
            }},
            "studies": [
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "BLACKBULL:VIX" }}, "plots": {{ "Plot": {{ "color": "#EF4444" }} }} }},
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "CAPITALCOM:DXY" }}, "plots": {{ "Plot": {{ "color": "#A78BFA" }} }} }},
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "OTCB:US10Y" }}, "plots": {{ "Plot": {{ "color": "#FF9800" }} }} }},
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "OTCB:US30Y" }}, "plots": {{ "Plot": {{ "color": "#00BFFF" }} }} }}
            ]
          }}
          );
          </script>
        </div>
        """
        components.html(tv_html, height=macro_height + 20)

    with commodities_col:
        st.markdown("#### 🪙 Commodities (Gold, Silver, UKOIL)")
        commodities_html = f"""
        <div class="tradingview-widget-container" style="height: {macro_height}px; width: 100%;">
          <div id="tradingview_commodities_v2" style="height: 100%; width: 100%;"></div>
          <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
          <script type="text/javascript">
          new TradingView.widget(
          {{
            "autosize": true,
            "symbol": "TVC:GOLD",
            "interval": "1",
            "timezone": "America/Sao_Paulo",
            "theme": "{theme}",
            "style": "2",
            "locale": "br",
            "toolbar_bg": "#f1f3f6",
            "enable_publishing": false,
            "hide_top_toolbar": false,
            "hide_side_toolbar": true,
            "allow_symbol_change": true,
            "save_image": true,
            "details": false,
            "hotlist": false,
            "calendar": false,
            "hide_volume": true,
            "container_id": "tradingview_commodities_v2",
            "studies": [
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "TVC:SILVER" }}, "plots": {{ "Plot": {{ "color": "#C0C0C0" }} }} }},
              {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "TVC:UKOIL" }}, "plots": {{ "Plot": {{ "color": "#006400" }} }} }}
            ]
          }}
          );
          </script>
        </div>
        """
        components.html(commodities_html, height=macro_height + 20)

    # Widget 2: Comparativo de Moedas vs DXY
    st.markdown("---")
    st.markdown("#### 💱 Comparativo de Moedas vs DXY (Escala em Porcentagem)")
    st.markdown("<p style='color:#888; font-size:0.85rem;'>Gráfico comparando o DXY (base em Branco) com as taxas Spot de Real Brasileiro (BRLUSD - Verde), Euro (EURUSD - Azul Claro) e Iene Japonês (JPYUSD - Vermelho).</p>", unsafe_allow_html=True)
    
    tv_html_currencies = f"""
    <div class="tradingview-widget-container" style="height: {c_height}px; width: 100%;">
      <div id="tradingview_currencies_v2" style="height: 100%; width: 100%;"></div>
      <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
      <script type="text/javascript">
      new TradingView.widget(
      {{
        "autosize": true,
        "symbol": "CAPITALCOM:DXY",
        "interval": "{interval}",
        "timezone": "America/Sao_Paulo",
        "theme": "{theme}",
        "style": "2",
        "locale": "br",
        "toolbar_bg": "#f1f3f6",
        "enable_publishing": false,
        "hide_top_toolbar": false,
        "hide_side_toolbar": true,
        "allow_symbol_change": true,
        "save_image": true,
        "details": false,
        "hotlist": false,
        "calendar": false,
        "hide_volume": true,
        "container_id": "tradingview_currencies_v2",
        "overrides": {{
            "mainSeriesProperties.lineStyle.color": "#FFFFFF",
            "mainSeriesProperties.lineStyle.linewidth": 3,
            "scalesProperties.scaleMode": 2
        }},
        "studies": [
          {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Session" }}, "plots": {{ "VWAP": {{ "color": "#FFD166" }} }} }},
          {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Week" }}, "plots": {{ "VWAP": {{ "color": "#06D6A0" }} }} }},
          {{ "id": "VWAP@tv-basicstudies", "inputs": {{ "Anchor Period": "Month" }}, "plots": {{ "VWAP": {{ "color": "#118AB2" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "FX_IDC:BRLUSD" }}, "plots": {{ "Plot": {{ "color": "#00FFA3" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "FX:EURUSD" }}, "plots": {{ "Plot": {{ "color": "#00BFFF" }} }} }},
          {{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "FX_IDC:JPYUSD" }}, "plots": {{ "Plot": {{ "color": "#FF4B4B" }} }} }}
        ]
      }}
      );
      </script>
    </div>
    """
    components.html(tv_html_currencies, height=c_height + 20)

    def render_macro_class_chart(title, description, container_id, main_symbol, main_color, overlays):
        class_chart_height = max(1050, min(c_height + 250, 1400))
        class_interval = "5"
        studies = ",\n          ".join(
            [
                '{{ "id": "Overlay@tv-basicstudies", "inputs": {{ "symbol": "{}" }}, "plots": {{ "Plot": {{ "color": "{}" }} }} }}'.format(symbol, color)
                for symbol, color, _label in overlays
            ]
        )
        legend_items = "".join(
            [
                f"<span style='display:inline-flex; align-items:center; gap:6px; margin-right:14px; margin-bottom:6px; color:#CBD5E1; font-size:0.78rem;'><i style='width:10px; height:10px; border-radius:50%; background:{color}; display:inline-block;'></i>{label}</span>"
                for symbol, color, label in [(main_symbol, main_color, "Base")] + overlays
            ]
        )
        st.markdown(f"#### {title}")
        st.markdown(
            f"<div style='color:#94A3B8; font-size:0.84rem; margin-bottom:8px;'>{description}</div>"
            f"<div style='margin-bottom:10px;'>{legend_items}</div>",
            unsafe_allow_html=True,
        )
        tv_html_class = f"""
        <div class="tradingview-widget-container" style="height: {class_chart_height}px; width: 100%;">
          <div id="{container_id}" style="height: 100%; width: 100%;"></div>
          <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
          <script type="text/javascript">
          new TradingView.widget(
          {{
            "autosize": true,
            "symbol": "{main_symbol}",
            "interval": "{class_interval}",
            "timezone": "America/Sao_Paulo",
            "theme": "{theme}",
            "style": "2",
            "locale": "br",
            "toolbar_bg": "#f1f3f6",
            "enable_publishing": false,
            "hide_top_toolbar": false,
            "hide_side_toolbar": true,
            "allow_symbol_change": true,
            "save_image": true,
            "details": false,
            "hotlist": false,
            "calendar": false,
            "hide_volume": true,
            "container_id": "{container_id}",
            "overrides": {{
                "mainSeriesProperties.lineStyle.color": "{main_color}",
                "mainSeriesProperties.lineStyle.linewidth": 3,
                "scalesProperties.scaleMode": 2
            }},
            "studies": [
              {studies}
            ]
          }}
          );
          </script>
        </div>
        """
        components.html(tv_html_class, height=class_chart_height + 20)

    st.markdown("---")
    st.markdown("### Comparativos por Classe Macro")
    st.markdown(
        "<p style='color:#94A3B8; font-size:0.88rem;'>Quatro leituras separadas por classe para comparar energia/metais, moedas, bolsas e juros globais na mesma escala visual.</p>",
        unsafe_allow_html=True,
    )

    commodity_col, fx_col, equity_col, bonds_col = st.columns(4, gap="medium")
    with commodity_col:
        render_macro_class_chart(
            "Commodities",
            "Energia, metais industriais e metais preciosos pela fonte ActivTrades.",
            "tradingview_macro_commodities_v1",
            "ACTIVTRADES:BRENT",
            "#22C55E",
            [
                ("ACTIVTRADES:LCRUDE", "#F97316", "Petroleo WTI"),
                ("ACTIVTRADES:NGAS", "#60A5FA", "Gas natural"),
                ("ACTIVTRADES:COPPERN2026", "#D97706", "Cobre"),
                ("ACTIVTRADES:GOLD", "#FACC15", "Ouro"),
                ("ACTIVTRADES:SILVER", "#E2E8F0", "Prata"),
            ],
        )
    with fx_col:
        render_macro_class_chart(
            "FX",
            "Moedas de commodities, safe havens/majors, emergentes e carry.",
            "tradingview_macro_fx_v1",
            "CAPITALCOM:DXY",
            "#F8FAFC",
            [
                ("OANDA:AUDUSD", "#22C55E", "AUDUSD"),
                ("OANDA:USDCAD", "#F97316", "USDCAD"),
                ("OANDA:GBPUSD", "#A855F7", "GBPUSD"),
                ("OANDA:EURUSD", "#38BDF8", "EURUSD"),
                ("FX_IDC:BRLUSD", "#FACC15", "BRLUSD"),
                ("OANDA:USDJPY", "#EF4444", "USDJPY"),
            ],
        )
    with equity_col:
        render_macro_class_chart(
            "Equity",
            "Indices globais pela fonte ActivTrades: volatilidade, EUA, Brasil, Europa e Japao.",
            "tradingview_macro_equity_v1",
            "ACTIVTRADES:USA500",
            "#A855F7",
            [
                ("ACTIVTRADES:VXX.US", "#EF4444", "VIX/VXX"),
                ("ACTIVTRADES:JP225", "#38BDF8", "Nikkei"),
                ("ACTIVTRADES:BRA50", "#22C55E", "IBOV/BRA50"),
                ("ACTIVTRADES:EURO50", "#F97316", "EuroStoxx"),
                ("ACTIVTRADES:USARUS", "#FACC15", "RTY/Russell"),
                ("ACTIVTRADES:USATEC", "#60A5FA", "Nasdaq"),
            ],
        )
    with bonds_col:
        render_macro_class_chart(
            "Bonds",
            "Curvas globais: EUA.",
            "tradingview_macro_bonds_v1",
            "OTCB:US10Y",
            "#FF9800",
            [
                ("OTCB:US02Y", "#FACC15", "2Y USA"),
                ("OTCB:US30Y", "#00BFFF", "30Y USA"),
            ],
        )


def render_tv_corr(container_id, main_sym, comp_sym, interval, height):
    """(Mantido para compatibilidade se necessário futuramente)"""
    pass

def pagina_painel_controle():
    import time
    import json
    st.markdown("### ⚙️ Central de Controle e Sincronização")
    st.write("Monitore o status das fontes de dados do seu terminal e force atualizações na nuvem de forma manual.")

    # 1. Busca dados do Supabase
    val_rtd, time_rtd, dt_rtd = fetch_app_state_with_time("dados_mercado")
    val_globais, time_globais, dt_globais = fetch_app_state_with_time("mercados_globais")
    val_ia, time_ia, dt_ia = fetch_app_state_with_time("ai_insight")
    val_report, time_report, dt_report = fetch_app_state_with_time("market_report")
    val_cal, time_cal, dt_cal = fetch_app_state_with_time("calendario_economico")
    val_fluxo, time_fluxo, dt_fluxo = fetch_app_state_with_time("fluxo_estrangeiro_b3")
    val_focus, time_focus, dt_focus = fetch_app_state_with_time("boletim_focus")

    # Calcula se os dados estão atualizados (B3 RTD - 30 segundos de tolerância)
    is_rtd_ok = False
    if dt_rtd:
        try:
            diff = (datetime.now(timezone.utc) - dt_rtd).total_seconds()
            if abs(diff) < 30:
                is_rtd_ok = True
        except Exception:
            pass

    # Status e cor dos badges
    def get_badge(status_ok, text_ok="🟢 ATUALIZADO", text_err="🔴 DESATUALIZADO / OFFLINE"):
        if status_ok:
            return f"<span style='color: #00FFA3; font-weight: bold;'>{text_ok}</span>"
        else:
            return f"<span style='color: #FF4B4B; font-weight: bold;'>{text_err}</span>"

    status_rtd = get_badge(is_rtd_ok, "🟢 EM OPERAÇÃO (TEMPO REAL)", "🔴 BRIDGE INDISPONÍVEL / OFFLINE")
    status_globais = get_badge(time_globais != "---" and "Erro" not in time_globais, "🟢 ATIVO", "🔴 INDISPONÍVEL")
    status_ia = get_badge(time_ia != "---" and "Erro" not in time_ia, "🟢 ATIVO", "🔴 INDISPONÍVEL")
    status_report = get_badge(time_report != "---" and "Erro" not in time_report, "🟢 ATIVO", "🔴 INDISPONÍVEL")
    status_cal = get_badge(time_cal != "---" and "Erro" not in time_cal, "🟢 ATIVO", "🔴 INDISPONÍVEL")
    status_fluxo = get_badge(time_fluxo != "---" and "Erro" not in time_fluxo, "🟢 ATIVO", "🔴 INDISPONÍVEL")
    status_focus = get_badge(time_focus != "---" and "Erro" not in time_focus, "🟢 ATIVO", "🔴 INDISPONÍVEL")

    # Exibe Grid de Status
    st.markdown("""
        <style>
        .status-table { width: 100%; border-collapse: collapse; margin-top: 15px; margin-bottom: 25px; }
        .status-table th, .status-table td { padding: 12px; text-align: left; border-bottom: 1px solid #222; }
        .status-table th { background-color: #111; color: #FF9800; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 1px; }
        .status-table td { font-size: 0.85rem; }
        </style>
    """, unsafe_allow_html=True)

    html = f"""
    <table class="status-table">
        <tr>
            <th>Fonte de Dados</th>
            <th>Status do Feed</th>
            <th>Última Sincronização (Brasília)</th>
            <th>Tipo</th>
        </tr>
        <tr>
            <td><b>ProfitChart B3 (RTD Local)</b></td>
            <td>{status_rtd}</td>
            <td>{time_rtd}</td>
            <td>Local COM (WIN/WDO)</td>
        </tr>
        <tr>
            <td><b>Mercados Globais (Yahoo Finance)</b></td>
            <td>{status_globais}</td>
            <td>{time_globais}</td>
            <td>Nuvem API (S&P 500, Moedas, Commodities)</td>
        </tr>
        <tr>
            <td><b>IA Analista (Gemini)</b></td>
            <td>{status_ia}</td>
            <td>{time_ia}</td>
            <td>Nuvem LLM</td>
        </tr>
        <tr>
            <td><b>Market Report (Gemini + RSS)</b></td>
            <td>{status_report}</td>
            <td>{time_report}</td>
            <td>Nuvem LLM / RSS Notícias</td>
        </tr>
        <tr>
            <td><b>Calendário Econômico (ForexFactory)</b></td>
            <td>{status_cal}</td>
            <td>{time_cal}</td>
            <td>Nuvem Scraping</td>
        </tr>
        <tr>
            <td><b>Fluxo Estrangeiro (B3 / DDM)</b></td>
            <td>{status_fluxo}</td>
            <td>{time_fluxo}</td>
            <td>Nuvem Scraping</td>
        </tr>
        <tr>
            <td><b>Boletim Focus (BCB)</b></td>
            <td>{status_focus}</td>
            <td>{time_focus}</td>
            <td>API Pública</td>
        </tr>
    </table>
    """
    st.markdown(html, unsafe_allow_html=True)

    st.warning("""
        ⚠️ **Nota sobre o ProfitChart B3 (RTD Local):** As cotações do Mini Índice (WIN), Mini Dólar (WDO) e a Escada de Níveis requerem que a sua plataforma ProfitChart esteja aberta localmente com o script `dashboard_bridge.py` em execução no seu computador. Essa conexão COM local não pode ser atualizada em nuvem sem a bridge física ativa.
    """)

    st.markdown("### 🔄 Sincronização Manual na Nuvem")
    st.write("Se o seu computador estiver desligado (sem a bridge rodando) ou você queira forçar a atualização imediata dos mercados globais, IA e notícias, use os botões abaixo:")

    c1, c2, c3 = st.columns(3)

    def run_update_task(name, func, key, success_msg):
        with st.spinner(f"Atualizando {name}..."):
            try:
                result = func()
                paths_map = {
                    "mercados_globais": ["mercados_globais.json", "execution/mercados_globais.json"],
                    "ai_insight": ["ai_insight.json", "execution/ai_insight.json"],
                    "market_report": ["market_report.json", "execution/market_report.json"],
                    "calendario_economico": ["calendario_economico.json", "execution/calendario_economico.json"],
                    "fluxo_estrangeiro_b3": ["fluxo_estrangeiro.json", "execution/fluxo_estrangeiro.json"],
                    "boletim_focus": ["focus_bcb.json", "execution/focus_bcb.json"]
                }
                
                if key == "mercados_globais":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                data = json.load(f)
                                ok, warning = sync_app_state_value(key, data)
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                            break
                            
                elif key == "ai_insight":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                new_insight = json.load(f)
                                ok, warning = sync_app_state_value(key, new_insight)
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                                
                                try:
                                    from execution.ai_insight_history import append_direction_history

                                    res = supabase.table("app_state").select("value").eq("key", "ai_insight_history").execute()
                                    history = res.data[0]["value"] if res.data else []
                                    updated_history, added = append_direction_history(history, new_insight)
                                    if added or updated_history != history:
                                        ok, warning = sync_app_state_value("ai_insight_history", updated_history)
                                        if not ok and warning:
                                            print(f"[WARN] ai_insight_history sync: {warning}")
                                except Exception as he:
                                    print(f"Erro histórico: {he}")
                            break
                            
                elif key == "market_report":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value(key, json.load(f))
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                            break
                            
                elif key == "calendario_economico":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value(key, json.load(f))
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                            break
                            
                elif key == "fluxo_estrangeiro_b3":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value(key, json.load(f))
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                            break
                            
                elif key == "boletim_focus":
                    for p in paths_map[key]:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value(key, json.load(f))
                                if not ok:
                                    st.warning(warning or f"Nao foi possivel sincronizar {name}.")
                                    return
                            break
                            
                st.success(success_msg)
                st.rerun()
            except Exception as e:
                st.error(f"Erro ao atualizar {name}: {e}")

    with c1:
        if st.button("📊 Atualizar Mercados Globais", use_container_width=True, help="Executa o coletor central, valida as cotações e publica o snapshot compartilhado."):
            with st.spinner("Coletando, validando e publicando o snapshot central..."):
                try:
                    from execution.market_data_engine import collect_and_publish_market_snapshot
                    snapshot = collect_and_publish_market_snapshot(supabase)
                    fetch_app_state_cached.clear()
                    quality = snapshot.get("metadata", {}).get("quote_quality", {})
                    st.success(
                        "Snapshot central atualizado: "
                        f"{quality.get('fresh', 0)} frescas, {quality.get('stale', 0)} atrasadas, "
                        f"{quality.get('unknown', 0)} sem horário."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Falha ao atualizar o snapshot de cotações: {exc}")

    with c2:
        if st.button("🤖 Atualizar IA & Market Report", use_container_width=True, help="Executa a análise macro da IA com Gemini e o Market Report de notícias diário."):
            import sys
            exec_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'execution'))
            if exec_path not in sys.path: sys.path.append(exec_path)
            from ai_analyst import generate_macro_insight
            from ai_insight_history import append_direction_history
            from market_report import generate_market_report
            
            with st.spinner("Atualizando IA Analista..."):
                try:
                    generate_macro_insight()
                    paths = ["ai_insight.json", "execution/ai_insight.json"]
                    for p in paths:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                new_insight = json.load(f)
                                ok, warning = sync_app_state_value("ai_insight", new_insight)
                                if not ok:
                                    st.warning(warning or "Nao foi possivel sincronizar a analise da IA.")
                                    return
                                
                                try:
                                    res = supabase.table("app_state").select("value").eq("key", "ai_insight_history").execute()
                                    history = res.data[0]["value"] if res.data else []
                                    updated_history, added = append_direction_history(history, new_insight)
                                    if added or updated_history != history:
                                        ok, warning = sync_app_state_value("ai_insight_history", updated_history)
                                        if not ok and warning:
                                            print(f"[WARN] ai_insight_history sync: {warning}")
                                except Exception as he:
                                    print(f"Erro histórico: {he}")
                            break
                    st.success("✅ Análise da IA atualizada!")
                except Exception as e:
                    st.error(f"Erro na IA Analista: {e}")
                    
            with st.spinner("Atualizando Market Report..."):
                try:
                    generate_market_report(force=True)
                    paths = ["market_report.json", "execution/market_report.json"]
                    for p in paths:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value("market_report", json.load(f))
                                if not ok:
                                    st.warning(warning or "Nao foi possivel sincronizar Market Report.")
                                    return
                            break
                    daily_paths = ["market_report_daily.json", "execution/market_report_daily.json"]
                    for p in daily_paths:
                        if os.path.exists(p):
                            with open(p, "r", encoding="utf-8") as f:
                                ok, warning = sync_app_state_value("market_report_daily", json.load(f))
                                if not ok:
                                    st.warning(warning or "Nao foi possivel sincronizar historico diario do Market Report.")
                                    return
                            break
                    st.success("✅ Market Report atualizado!")
                except Exception as e:
                    st.error(f"Erro no Market Report: {e}")
            st.rerun()

    with c3:
        if st.button("📅 Atualizar Dados (Calendário, Fluxo, Focus)", use_container_width=True, help="Busca o calendário, fluxo B3 e Focus."):
            import sys
            exec_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'execution'))
            if exec_path not in sys.path: sys.path.append(exec_path)
            
            from fetch_calendar import fetch_economic_calendar
            run_update_task("Calendário Econômico", fetch_economic_calendar, "calendario_economico", "✅ Calendário Econômico atualizado!")
            
            from fetch_foreign_flow import fetch_foreign_flow, save_flow_data
            def fetch_and_save_flow():
                records = fetch_foreign_flow()
                if records: save_flow_data(records, "fluxo_estrangeiro.json")
            run_update_task("Fluxo Estrangeiro", fetch_and_save_flow, "fluxo_estrangeiro_b3", "✅ Fluxo Estrangeiro atualizado!")
            
            from fetch_focus import fetch_focus_bcb, save_focus_data
            def fetch_and_save_focus():
                data = fetch_focus_bcb()
                if data: save_focus_data(data, "focus_bcb.json")
            run_update_task("Boletim Focus", fetch_and_save_focus, "boletim_focus", "✅ Boletim Focus atualizado!")

    st.markdown("---")
    st.markdown("### ☁️ Configurando Automação 24/7 Gratuita no GitHub")
    st.write("""
        Para que o seu site **nunca fique desatualizado** (mesmo com o seu computador desligado), configuramos um fluxo de trabalho automatizado (GitHub Actions) no seu repositório.
        
        Esse fluxo roda silenciosamente na nuvem a **cada hora**, buscando cotações globais, notícias e gerando relatórios de IA automaticamente.
        
        **Para ativá-lo, você só precisa cadastrar suas credenciais nas configurações do seu repositório no GitHub:**
        
        1. Acesse o seu repositório no **GitHub**.
        2. Vá em **Settings** (Configurações) > **Secrets and variables** > **Actions**.
        3. Clique em **New repository secret** (Novo segredo) e adicione as seguintes chaves:
           - Nome: `SUPABASE` | Valor: *Sua URL do Supabase*
           - Nome: `SUPABASE_SERVICE` | Valor: *Sua chave server/service do Supabase*
           - Nome: `GEMINI_API_KEY` | Valor: *Sua API Key do Google Gemini*
        
        Pronto! Com isso cadastrado, o GitHub atualizará o seu site automaticamente 24 horas por dia, 7 dias por semana, sem que você precise deixar nenhum código rodando no seu computador!
    """)

def pagina_gestao_risco():
    """Página de Gestão de Risco com backtest manual por estratégia."""
    import json, base64, uuid
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    st.markdown("### 🛡️ Gestão de Risco & Backtest por Estratégia")
    st.markdown("<p style='color:#888; font-size:0.9rem;'>Registre suas operações por estratégia, acompanhe a curva de capital individual, compare estratégias e receba análise IA de performance.</p>", unsafe_allow_html=True)

    # ── CSS ──
    st.markdown("""
    <style>
    .risk-card { background: #111; border: 1px solid #222; border-radius: 8px; padding: 20px; margin-bottom: 16px; }
    .risk-metric { font-size: 2rem; font-weight: bold; color: #FFF; }
    .risk-label  { font-size: 0.7rem; color: #888; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 4px; }
    .ai-feedback  { background:#0A0A0A; border:1px solid #333; border-left:6px solid #FF9800; padding:20px; border-radius:8px; margin-top:12px; color:#E0E0E0; font-size:0.9rem; line-height:1.7; }
    </style>
    """, unsafe_allow_html=True)

    # ══════════════════════════════════════════════════
    # BLOCO 1 — Calculadora de Tamanho de Posição
    # ══════════════════════════════════════════════════
    with st.expander("📐 Calculadora de Tamanho de Posição", expanded=False):
        col_p, col_m = st.columns([1, 1])
        with col_p:
            capital_total   = st.number_input("Capital Total (R$)", min_value=1000.0, value=10000.0, step=500.0, format="%.2f", key="risk_capital")
            risco_por_trade = st.slider("Risco por Trade (%)", 0.5, 5.0, 1.0, 0.25, key="risk_pct", format="%.2f%%")
        with col_m:
            stop_pontos     = st.number_input("Stop Loss (pontos)", min_value=1.0, value=50.0, step=5.0, key="risk_stop")
            valor_por_ponto = st.number_input("Valor por Contrato/Ponto (R$)", min_value=0.1, value=0.20, step=0.05, format="%.2f", key="risk_vpp")

        risco_valor = capital_total * (risco_por_trade / 100.0)
        denom       = stop_pontos * valor_por_ponto
        tamanho_pos = risco_valor / denom if denom > 0 else 0
        alv_2r      = risco_valor * 2
        stop_total  = stop_pontos * valor_por_ponto * tamanho_pos

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Risco (R$)",      f"R$ {risco_valor:,.2f}")
        m2.metric("Contratos",       f"{tamanho_pos:.1f}")
        m3.metric("Stop Total (R$)", f"R$ {stop_total:,.2f}")
        m4.metric("Alvo 2:1 (R$)",  f"R$ {alv_2r:,.2f}")

    st.markdown("---")

    # ══════════════════════════════════════════════════
    # BLOCO 2 — Registro Manual de Trades por Estratégia
    # ══════════════════════════════════════════════════
    st.markdown("#### ✏️ Registro de Trades por Estratégia")

    # Carrega histórico persistido (Supabase → local)
    if "manual_trades" not in st.session_state:
        st.session_state["manual_trades"] = load_manual_trades()

    trades: list = st.session_state["manual_trades"]

    # Deriva lista de estratégias já cadastradas
    estrategias_existentes = sorted(set(t.get("estrategia", "") for t in trades if t.get("estrategia")))

    col_form, col_hist = st.columns([1, 1.4], gap="large")

    with col_form:
        st.markdown("<div style='background:#0d0d0d; border:1px solid #1e1e1e; border-radius:10px; padding:18px;'>", unsafe_allow_html=True)
        st.markdown("<div class='risk-label'>📋 Novo Trade</div>", unsafe_allow_html=True)

        with st.form("form_novo_trade", clear_on_submit=True):
            opcoes_estrategia = ["+ Nova Estratégia"] + estrategias_existentes
            sel = st.selectbox("Estratégia", opcoes_estrategia, key="form_sel_estrategia")
            nova_nome = ""
            if sel == "+ Nova Estratégia":
                nova_nome = st.text_input("Nome da nova estratégia",
                                          placeholder="Ex: Wyckoff M5, Filippo M15, ICT HTF...",
                                          key="form_nova_nome")
            estrategia_final = nova_nome.strip() if sel == "+ Nova Estratégia" else sel

            c1f, c2f = st.columns(2)
            with c1f:
                ativo    = st.text_input("Ativo", placeholder="WIN, WDO, EURUSD", key="form_ativo")
                direcao  = st.selectbox("Direção", ["Compra", "Venda"], key="form_dir")
            with c2f:
                resultado  = st.number_input("Resultado (R$)", value=0.0, step=10.0, format="%.2f", key="form_res")
                data_trade = st.date_input("Data do Trade", value=datetime.now().date(), key="form_data")

            obs = st.text_input("Observação (opcional)",
                                placeholder="Ex: Setup no teste de estrutura...", key="form_obs")

            submitted = st.form_submit_button("➕ Registrar Trade",
                                              use_container_width=True, type="primary")

        if submitted:
            if not estrategia_final:
                st.warning("⚠️ Informe o nome da estratégia.")
            else:
                novo_trade = {
                    "id":         str(uuid.uuid4())[:8],
                    "estrategia": estrategia_final,
                    "ativo":      ativo.upper().strip() if ativo else "—",
                    "direcao":    direcao,
                    "resultado":  resultado,
                    "data":       str(data_trade),
                    "obs":        obs,
                }
                trades.append(novo_trade)
                st.session_state["manual_trades"] = trades
                save_manual_trades(trades)
                st.success(f"✅ Trade registrado em **{estrategia_final}**: R$ {resultado:+.2f}")
                st.rerun()

    with col_hist:
        if trades:
            st.markdown(f"<div class='risk-label'>📚 Histórico — {len(trades)} operações</div>",
                        unsafe_allow_html=True)
            df_hist = pd.DataFrame(trades)
            df_hist["resultado"] = pd.to_numeric(df_hist["resultado"], errors="coerce").fillna(0)
            df_hist_show = df_hist[["data", "estrategia", "ativo", "direcao", "resultado", "obs"]].copy()
            df_hist_show.columns = ["Data", "Estratégia", "Ativo", "Dir.", "Resultado (R$)", "Obs."]
            df_hist_show = df_hist_show.sort_values("Data", ascending=False)

            def color_row(row):
                c = "#003318" if row["Resultado (R$)"] >= 0 else "#330000"
                return [f"background-color: {c}" for _ in row]

            styled = (
                df_hist_show.style
                .apply(color_row, axis=1)
                .format({"Resultado (R$)": "R$ {:+,.2f}"})
                .set_properties(**{"font-size": "0.78rem", "color": "#DDD"})
            )
            st.dataframe(styled, use_container_width=True, hide_index=True, height=260)

            # Exclusão por índice
            col_del1, col_del2 = st.columns([2, 1])
            with col_del1:
                labels_del = [
                    f"{t['data']} | {t['estrategia']} | R$ {float(t.get('resultado', 0)):+.2f}"
                    for t in trades
                ]
                idx_del = st.selectbox(
                    "Selecionar trade para excluir",
                    options=range(len(trades)),
                    format_func=lambda i: labels_del[i],
                    key="sel_del_trade"
                )
            with col_del2:
                st.markdown("<div style='margin-top:24px;'></div>", unsafe_allow_html=True)
                if st.button("🗑️ Excluir", key="btn_del_trade", use_container_width=True):
                    trades.pop(idx_del)
                    st.session_state["manual_trades"] = trades
                    save_manual_trades(trades)
                    st.success("Trade excluído.")
                    st.rerun()

            if st.button("🗑️ Limpar TODO o histórico", key="btn_clear_all", type="secondary"):
                st.session_state["manual_trades"] = []
                save_manual_trades([])
                st.rerun()
        else:
            st.info("📭 Nenhum trade registrado ainda. Use o formulário ao lado para começar.")

    st.markdown("---")

    # ══════════════════════════════════════════════════
    # BLOCO 3 — Gráficos e Métricas por Estratégia
    # ══════════════════════════════════════════════════
    st.markdown("#### 📊 Performance por Estratégia")

    if not trades:
        st.info("✏️ Registre operações para visualizar os gráficos de rentabilidade.")
    else:
        df_all = pd.DataFrame(trades)
        df_all["resultado"] = pd.to_numeric(df_all["resultado"], errors="coerce").fillna(0)
        df_all["data"]      = pd.to_datetime(df_all["data"], errors="coerce")
        df_all = df_all.sort_values("data").reset_index(drop=True)

        estrategias_list = sorted(df_all["estrategia"].unique().tolist())

        tab_todas, *tabs_ind = st.tabs(
            ["📈 Todas Consolidadas"] + [f"🎯 {e}" for e in estrategias_list]
        )

        # ── Aba Consolidada ──
        with tab_todas:
            _plot_rentabilidade_df(df_all, "Curva de Capital Consolidada — Todas as Estratégias")

            st.markdown("##### 📊 Comparativo entre Estratégias")
            resumo = []
            for est in estrategias_list:
                df_e  = df_all[df_all["estrategia"] == est]
                res   = df_e["resultado"].tolist()
                n_e   = len(res)
                wins  = sum(1 for r in res if r > 0)
                total = sum(res)
                wr_e  = wins / n_e * 100 if n_e else 0
                gross_w = sum(r for r in res if r > 0)
                gross_l = abs(sum(r for r in res if r < 0))
                pf_e = gross_w / gross_l if gross_l else float("inf")
                peak_e = s_e = max_dd_e = 0.0
                for r in res:
                    s_e += r
                    if s_e > peak_e: peak_e = s_e
                    dd_e = peak_e - s_e
                    if dd_e > max_dd_e: max_dd_e = dd_e
                resumo.append({
                    "Estratégia":    est,
                    "Trades":        n_e,
                    "Win Rate":      f"{wr_e:.0f}%",
                    "Total (R$)":    total,
                    "Profit Factor": f"{pf_e:.2f}" if pf_e != float("inf") else "∞",
                    "Max DD (R$)":   max_dd_e,
                })

            df_resumo = pd.DataFrame(resumo)
            cores_bar = ["#00FFA3" if v >= 0 else "#FF4B4B" for v in df_resumo["Total (R$)"]]

            fig_comp = go.Figure(go.Bar(
                x=df_resumo["Estratégia"],
                y=df_resumo["Total (R$)"],
                marker_color=cores_bar,
                text=[f"R$ {v:+,.0f}" for v in df_resumo["Total (R$)"]],
                textposition="outside",
                marker_line_width=0,
            ))
            fig_comp.update_layout(
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                font=dict(color="#E0E0E0", size=11),
                margin=dict(l=10, r=10, t=30, b=10), height=280,
                xaxis=dict(showgrid=False, color="#888"),
                yaxis=dict(showgrid=True, gridcolor="#1a1a1a", zeroline=True,
                           zerolinecolor="#444", tickprefix="R$ "),
                showlegend=False,
            )
            fig_comp.add_hline(y=0, line_dash="dot", line_color="#444")
            st.plotly_chart(fig_comp, use_container_width=True, config={"displayModeBar": False})

            def _color_total(val):
                return "color: #00FFA3; font-weight:bold" if val >= 0 else "color: #FF4B4B; font-weight:bold"

            resumo_styler = df_resumo.style
            if hasattr(resumo_styler, "map"):
                resumo_styler = resumo_styler.map(_color_total, subset=["Total (R$)"])
            else:
                resumo_styler = resumo_styler.applymap(_color_total, subset=["Total (R$)"])
            styled_resumo = (
                resumo_styler
                .format({"Total (R$)": "R$ {:+,.2f}", "Max DD (R$)": "R$ {:.2f}"})
                .set_properties(**{"font-size": "0.82rem", "color": "#DDD",
                                   "background-color": "#0d0d0d"})
            )
            st.dataframe(styled_resumo, use_container_width=True, hide_index=True)

        # ── Abas individuais ──
        for tab_e, est in zip(tabs_ind, estrategias_list):
            with tab_e:
                df_e = df_all[df_all["estrategia"] == est].reset_index(drop=True)
                _plot_rentabilidade_df(df_e, f"Curva de Capital — {est}")

    st.markdown("---")

    # ══════════════════════════════════════════════════
    # BLOCO 4 — Upload + Análise IA
    # ══════════════════════════════════════════════════
    with st.expander("🤖 Análise IA de Relatório (Upload CSV/Excel/Imagem)", expanded=False):
        st.markdown("<p style='color:#666; font-size:0.8rem;'>Aceita: Excel (.xlsx), CSV, ou imagem (print/foto)</p>",
                    unsafe_allow_html=True)
        col_up, col_p2 = st.columns([1.5, 1])
        with col_up:
            uploaded_file = st.file_uploader(
                "Selecione o arquivo",
                type=["xlsx", "csv", "png", "jpg", "jpeg", "webp"],
                label_visibility="collapsed", key="risk_upload"
            )
        with col_p2:
            cap_ia = st.number_input("Capital (R$)", min_value=1000.0, value=10000.0,
                                     step=500.0, format="%.2f", key="risk_cap_ia")
            rpc_ia = st.slider("Risco/Trade (%)", 0.5, 5.0, 1.0, 0.25,
                               key="risk_pct_ia", format="%.2f%%")
            stp_ia = st.number_input("Stop (pts)", min_value=1.0, value=50.0,
                                     step=5.0, key="risk_stop_ia")
            vpp_ia = st.number_input("Vlr/Ponto (R$)", min_value=0.1, value=0.20,
                                     step=0.05, format="%.2f", key="risk_vpp_ia")

        if uploaded_file:
            file_ext = uploaded_file.name.split(".")[-1].lower()
            df_trades_ia = None
            img_b64 = None

            if file_ext in ["csv", "xlsx"]:
                try:
                    df_trades_ia = (pd.read_csv(uploaded_file) if file_ext == "csv"
                                    else pd.read_excel(uploaded_file))
                    st.success(f"✅ {len(df_trades_ia)} registros carregados.")
                    with st.expander("Pré-visualização", expanded=False):
                        st.dataframe(df_trades_ia.head(30), use_container_width=True, hide_index=True)
                except Exception as e:
                    st.error(f"Erro ao ler arquivo: {e}")
            else:
                img_bytes = uploaded_file.read()
                img_b64 = base64.b64encode(img_bytes).decode()
                st.image(img_bytes, caption="Relatório enviado", use_column_width=True)

            risco_v = cap_ia * (rpc_ia / 100.0)
            den2    = stp_ia * vpp_ia
            tam_ia  = risco_v / den2 if den2 > 0 else 0

            if st.button("🤖 Analisar com IA", use_container_width=True,
                         type="primary", key="btn_ia_analise"):
                api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
                try:
                    api_key = api_key or st.secrets.get(
                        "GOOGLE_API_KEY", st.secrets.get("GEMINI_API_KEY", ""))
                except Exception:
                    pass
                if not api_key:
                    st.error("🔑 Configure GOOGLE_API_KEY nos segredos.")
                else:
                    import google.generativeai as genai
                    genai.configure(api_key=api_key)
                    prompt_base = f"""
Você é um Coach de Trading e Gestor de Risco profissional. Analise o relatório e forneça:

PARÂMETROS: Capital R$ {cap_ia:,.2f} | Risco {rpc_ia:.2f}% | Stop {stp_ia:.0f}pts | Vlr/ponto R$ {vpp_ia:.2f} | Sizing calculado: {tam_ia:.1f} contratos

RELATÓRIO: {df_trades_ia.to_string() if df_trades_ia is not None else '[Imagem enviada]'}

Forneça:
1. 📊 DIAGNÓSTICO (Win Rate, Profit Factor, Max Drawdown, R/R médio)
2. 📐 SIZING RECOMENDADO (manter, aumentar ou reduzir {tam_ia:.1f} contratos — justifique)
3. 🧠 ANÁLISE PSICOLÓGICA (overtrading, revenge, FOMO, cortar gains, deixar losses)
4. 🎯 TOP 3 AÇÕES para os próximos 30 dias
5. ⚠️ ALERTAS DE RISCO críticos
Seja direto e cirúrgico.
                    """
                    with st.spinner("🧠 Analisando..."):
                        try:
                            model = genai.GenerativeModel("gemini-2.0-flash")
                            if img_b64:
                                mime = f"image/{file_ext if file_ext != 'jpg' else 'jpeg'}"
                                response = model.generate_content(
                                    [prompt_base, {"mime_type": mime, "data": img_b64}])
                            else:
                                response = model.generate_content(prompt_base)
                            st.session_state["risco_ia_resultado"] = response.text
                        except Exception as e:
                            st.error(f"Erro na análise IA: {e}")

        if "risco_ia_resultado" in st.session_state:
            ia_text = st.session_state["risco_ia_resultado"]
            st.markdown(
                f"<div class='ai-feedback'>"
                f"{sanitize_text(ia_text).replace(chr(10), '<br>')}"
                f"</div>",
                unsafe_allow_html=True
            )


def _plot_rentabilidade_df(df: "pd.DataFrame", titulo: str = "Curva de Capital"):
    """Plota gráfico premium de rentabilidade acumulada a partir de um DataFrame de trades."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    if df.empty:
        st.info("Nenhum dado para exibir.")
        return

    df = df.copy()
    df["resultado"] = pd.to_numeric(df["resultado"], errors="coerce").fillna(0)
    resultados = df["resultado"].tolist()
    acumulado  = []
    soma = 0.0
    for r in resultados:
        soma += r
        acumulado.append(soma)

    n      = len(acumulado)
    trades = list(range(1, n + 1))
    ultimo = acumulado[-1]
    wins   = sum(1 for r in resultados if r > 0)
    wr     = wins / n * 100 if n else 0
    gross_w = sum(r for r in resultados if r > 0)
    gross_l = abs(sum(r for r in resultados if r < 0))
    pf      = gross_w / gross_l if gross_l else float("inf")
    peak = max_dd = 0.0
    for v in acumulado:
        if v > peak: peak = v
        dd = peak - v
        if dd > max_dd: max_dd = dd

    cores_barras = ["#00FFA3" if r >= 0 else "#FF4B4B" for r in resultados]
    color_tot    = "#00FFA3" if ultimo >= 0 else "#FF4B4B"
    pf_str = f"{pf:.2f}" if pf != float("inf") else "∞"

    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True,
        row_heights=[0.65, 0.35], vertical_spacing=0.06,
        subplot_titles=(titulo, "Resultado por Trade (R$)")
    )
    fig.add_trace(go.Scatter(
        x=trades, y=acumulado, mode="lines+markers",
        line=dict(color="#FF9800", width=2.5),
        marker=dict(size=5, color="#FF9800"),
        fill="tozeroy", fillcolor="rgba(255,152,0,0.08)",
        name="Capital Acumulado"
    ), row=1, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="#444", row=1, col=1)
    fig.add_trace(go.Bar(
        x=trades, y=resultados,
        marker_color=cores_barras, name="Resultado",
        marker_line_width=0, opacity=0.85
    ), row=2, col=1)
    fig.add_annotation(
        text=(f"Total: R$ {ultimo:+,.2f} | Win Rate: {wr:.0f}% | "
              f"Profit Factor: {pf_str} | Max DD: R$ {max_dd:,.2f}"),
        xref="paper", yref="paper", x=0.5, y=1.02,
        showarrow=False, font=dict(size=11, color=color_tot),
        bgcolor="rgba(0,0,0,0.5)"
    )
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family='"Roboto Mono", monospace', color="#E0E0E0", size=11),
        margin=dict(l=10, r=10, t=40, b=10), height=440,
        showlegend=False,
        xaxis2=dict(title="Nº do Trade", showgrid=False, color="#888"),
        yaxis=dict(showgrid=True, gridcolor="#1a1a1a", zeroline=True,
                   zerolinecolor="#444", tickprefix="R$ "),
        yaxis2=dict(showgrid=True, gridcolor="#1a1a1a", zeroline=True,
                    zerolinecolor="#444", tickprefix="R$ "),
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Total Trades",  n)
    c2.metric("Win Rate",      f"{wr:.1f}%")
    c3.metric("Resultado",     f"R$ {ultimo:+,.2f}")
    c4.metric("Profit Factor", pf_str)
    c5.metric("Max Drawdown",  f"R$ {max_dd:,.2f}")


@st.fragment(run_every=2)
def pagina_cryptodash():
    """Exchange-driven quote board using Binance, BingX, then OKX."""
    import html as html_lib
    import math
    from execution.cryptodash import (
        ASSETS,
        COMMODITIES,
        FX_ASSETS,
        INDEX_ASSETS,
        SECURITIES,
        SEVEN_MAGNIFICAS,
        asset_display_name,
        asset_fallback_mark,
        asset_logo_url,
        quote_change_direction,
    )
    import time

    st.title("CRIPTODASH")
    st.caption("Mercado 24h · Cripto, ações, índices, commodities e câmbio")
    refresh_col, info_col = st.columns([1, 4])
    with refresh_col:
        if st.button("Atualizar cotações", type="primary", key="cryptodash_refresh"):
            st.session_state["cryptodash_refresh_key"] = st.session_state.get("cryptodash_refresh_key", 0) + 1
            load_cryptodash_quotes.clear()
    with info_col:
        st.caption("WebSocket contínuo · painel atualiza a cada 2 s · REST a cada 30 s como reserva · derivativos não representam posse do ativo-objeto")

    try:
        snapshot = load_cryptodash_quotes(int(st.session_state.get("cryptodash_refresh_key", 0)))
    except Exception as exc:
        st.error(f"Não foi possível carregar as cotações: {exc}")
        return

    quotes = snapshot.get("quotes", [])
    realtime_hub = get_cryptodash_realtime_hub()
    realtime_hub.configure(snapshot.get("realtime_subscriptions", {}))
    live_quotes = realtime_hub.latest_quotes()
    live_assets = set()
    realtime_snapshot = []
    for quote in quotes:
        quote = dict(quote)
        live_key = (quote.get("exchange"), quote.get("asset"), quote.get("market_type"))
        live_quote = live_quotes.get(live_key)
        if live_quote and time.time() - live_quote["received_at"] <= 15:
            quote.update({key: live_quote[key] for key in (
                "price", "change_pct_24h", "quote_volume_24h", "high_24h", "low_24h", "timestamp_ms"
            )})
            quote["source"] = "WebSocket"
            quote["age_seconds"] = max(0, round(time.time() - live_quote["received_at"]))
            quote["stale"] = False
            live_assets.add(quote.get("asset"))
        realtime_snapshot.append(quote)
    quotes = realtime_snapshot
    ws_status = realtime_hub.statuses()
    unsupported = snapshot.get("unsupported", [])
    provider_issues = snapshot.get("provider_errors", {})
    binance_count = sum(q.get("exchange") == "Binance" for q in quotes)
    fallback_count = len(quotes) - binance_count
    ws_connected = sum(status.get("state") == "conectado" for status in ws_status.values())
    st.caption(f"{len(quotes)} ativos · WebSocket {len(live_assets)}/{len(quotes)} · {ws_connected} conexões ativas · REST como fallback")
    counts = snapshot.get("universe_counts", {})
    st.caption(
        "Universo: "
        f"{counts.get('Cripto', 0)} cripto · {counts.get('7 Magníficas', 0)} 7 Magníficas · "
        f"{counts.get('Índices', 0)} índices · {counts.get('Ações/ETFs', 0)} ações/ETFs · "
        f"{counts.get('Commodities', 0)} commodities · {counts.get('FX', 0)} pares FX"
    )
    if not any(any(code in str(row.get("display_name", "")).upper() for code in ("IBOV", "BOVESPA", "BOVA11")) for row in quotes):
        st.caption("Ibovespa/BOVA11: sem contrato perpétuo correspondente nas listas públicas atuais das exchanges consultadas.")
    if provider_issues.get("Binance"):
        st.warning("Binance com falha parcial; o painel usa os dados disponíveis e tenta os fallbacks. " + provider_issues["Binance"])
    elif binance_count == 0:
        st.info("Nenhuma cotação atual veio da Binance; verificando OKX e BingX como fallback.")
    else:
        st.caption(f"Binance principal ativa: {binance_count} ativos selecionados.")

    quote_by_asset = {row.get("asset"): row for row in quotes}
    catalog = snapshot.get("asset_catalog", {})
    dynamic_by_class = {}
    for asset, metadata in catalog.items():
        if metadata.get("dynamic") and asset in quote_by_asset:
            dynamic_by_class.setdefault(metadata.get("asset_class", "Cripto"), []).append(asset)
    for category, assets in dynamic_by_class.items():
        assets.sort(
            key=lambda asset: float(quote_by_asset[asset].get("quote_volume_24h") or 0),
            reverse=True,
        )
    index_set = set(INDEX_ASSETS)
    seven_set = set(SEVEN_MAGNIFICAS)
    other_securities = [asset for asset in SECURITIES if asset not in seven_set and asset not in index_set]
    groups = [
        ("CRIPTO", ASSETS + dynamic_by_class.get("Cripto", [])),
        ("7 MAGNÍFICAS", SEVEN_MAGNIFICAS + dynamic_by_class.get("7 Magníficas", [])),
        ("ÍNDICES", INDEX_ASSETS + dynamic_by_class.get("Índices", [])),
        ("AÇÕES / ETFs", other_securities + dynamic_by_class.get("Ações/ETFs", [])),
        ("COMMODITIES", COMMODITIES + dynamic_by_class.get("Commodities", [])),
        ("FX", FX_ASSETS),
    ]
    palette = ["#F7931A", "#22C55E", "#38BDF8", "#F97316", "#A78BFA", "#14B8A6", "#F43F5E", "#EAB308"]
    board_columns = []
    now_monotonic = time.monotonic()
    last_prices = dict(st.session_state.get("cryptodash_last_prices", {}))
    flash_until = dict(st.session_state.get("cryptodash_flash_until", {}))
    flash_direction = dict(st.session_state.get("cryptodash_flash_direction", {}))
    for heading, assets in groups:
        rows_html = []
        for asset in assets:
            quote = quote_by_asset.get(asset)
            if not quote:
                if asset in unsupported:
                    label = html_lib.escape(asset_display_name(asset))
                    rows_html.append(f"<div class='cd-missing'><span>{label}</span><small>sem cotação</small></div>")
                continue
            price = float(quote.get("price") or 0)
            direction = quote_change_direction(last_prices.get(asset), price)
            if direction:
                flash_until[asset] = now_monotonic + 1.5
                flash_direction[asset] = direction
            last_prices[asset] = price
            pulse_class = ""
            if now_monotonic < flash_until.get(asset, 0):
                pulse_class = f" cd-flash-{flash_direction.get(asset, '')}"
            decimals = 2 if price >= 1 else min(10, max(4, int(math.ceil(-math.log10(price))) + 2)) if price > 0 else 2
            price_text = f"{price:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
            change = float(quote.get("change_pct_24h") or 0)
            change_class = "cd-up" if change >= 0 else "cd-down"
            change_text = f"{change:+.2f}%".replace(".", ",")
            name = html_lib.escape(quote.get("display_name") or asset_display_name(asset))
            logo_url = html_lib.escape(quote.get("logo_url") or asset_logo_url(asset), quote=True)
            mark = html_lib.escape(quote.get("fallback_mark") or asset_fallback_mark(asset))
            color = palette[sum(ord(char) for char in asset) % len(palette)]
            freshness = "WebSocket ao vivo" if quote.get("source") == "WebSocket" else "REST atrasado" if quote.get("stale") else "REST fallback"
            title = html_lib.escape(f"{quote.get('exchange', '')} · {quote.get('market_type', '')} · {freshness}", quote=True)
            logo = (
                f"<span class='cd-mark' style='--mark-color:{color}'>{mark}</span>"
                if not logo_url else
                f"<span class='cd-brand' style='--mark-color:{color}'><span class='cd-mark'>{mark}</span>"
                f"<img src='{logo_url}' alt='' loading='lazy' onerror='this.style.display=\"none\"'></span>"
            )
            rows_html.append(
                f"<div class='cd-row{pulse_class}' title='{title}'>"
                f"{logo}<span class='cd-name'>{name}</span>"
                f"<span class='cd-numbers'><b>{price_text}</b><small class='{change_class}'>{change_text}</small></span>"
                "</div>"
            )
        board_columns.append(
            f"<section class='cd-class'><h3>{html_lib.escape(heading)}</h3>{''.join(rows_html) or '<div class=\"cd-empty\">Sem ativos</div>'}</section>"
        )
    st.session_state["cryptodash_last_prices"] = last_prices
    st.session_state["cryptodash_flash_until"] = flash_until
    st.session_state["cryptodash_flash_direction"] = flash_direction

    board_css = """
    <style>
      .cd-scroll{width:100%;overflow-x:auto;scrollbar-color:#394354 #11151b;}
      .cd-board{display:grid;grid-template-columns:repeat(6,minmax(205px,1fr));min-width:1320px;background:#0d1015;color:#eef2f6;}
      .cd-class{min-width:0;max-height:72vh;overflow-y:auto;overscroll-behavior:contain;padding:0 12px 8px;border-right:1px solid #252b34;scrollbar-color:#394354 #11151b;}
      .cd-class:last-child{border-right:0;}
      .cd-class h3{height:32px;margin:0 0 3px;display:flex;align-items:center;justify-content:center;border-bottom:1px solid #252b34;color:#8d9aab;font-size:10px;font-weight:800;letter-spacing:1.2px;}
      .cd-row{min-height:43px;display:grid;grid-template-columns:28px minmax(48px,1fr) max-content;align-items:center;column-gap:8px;border-bottom:1px solid #1e242c;padding:5px 2px;}
      .cd-row:last-child{border-bottom:0;}
      @keyframes cd-pulse-green{0%,100%{background:transparent}14%,42%,70%{background:rgba(22,199,132,.28)}28%,56%,84%{background:rgba(22,199,132,.06)}}
      @keyframes cd-pulse-red{0%,100%{background:transparent}14%,42%,70%{background:rgba(234,57,67,.3)}28%,56%,84%{background:rgba(234,57,67,.06)}}
      .cd-flash-up{animation:cd-pulse-green 1.2s ease-out both}.cd-flash-down{animation:cd-pulse-red 1.2s ease-out both}
      .cd-flash-up .cd-numbers b,.cd-flash-up .cd-numbers small{color:#16c784!important}
      .cd-flash-down .cd-numbers b,.cd-flash-down .cd-numbers small{color:#ea3943!important}
      @media(prefers-reduced-motion:reduce){.cd-flash-up,.cd-flash-down{animation:none}}
      .cd-brand,.cd-mark{position:relative;width:26px;height:26px;display:flex;align-items:center;justify-content:center;border-radius:50%;background:#202731;color:#f3f6fa;font-size:10px;font-weight:800;overflow:hidden;}
      .cd-mark{background:color-mix(in srgb,var(--mark-color) 24%,#141a22);color:#f7f9fb;}
      .cd-brand .cd-mark{position:absolute;inset:0;}
      .cd-brand img{position:absolute;inset:0;width:26px;height:26px;object-fit:contain;border-radius:50%;background:#171c23;}
      .cd-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:700;color:#e5eaf0;}
      .cd-numbers{text-align:right;white-space:nowrap;}
      .cd-numbers b{display:block;font-size:12px;line-height:1.2;font-weight:750;color:#f3f5f8;font-variant-numeric:tabular-nums;}
      .cd-numbers small{display:block;margin-top:2px;font-size:10px;font-weight:700;font-variant-numeric:tabular-nums;}
      .cd-up{color:#16c784;}.cd-down{color:#ea3943;}
      .cd-missing{display:flex;align-items:center;justify-content:space-between;min-height:38px;border-bottom:1px solid #1e242c;color:#bbc4cf;font-size:11px;}
      .cd-missing small,.cd-empty{color:#687586;font-size:10px;}
      @media(max-width:1550px){.cd-board{grid-template-columns:repeat(3,minmax(220px,1fr));min-width:0}.cd-class:nth-child(3){border-right:0}.cd-class:nth-child(n+4){margin-top:16px}}
      @media(max-width:760px){.cd-board{grid-template-columns:repeat(2,minmax(150px,1fr));min-width:0}.cd-class:nth-child(3){border-right:1px solid #252b34}.cd-class:nth-child(even){border-right:0}.cd-class:nth-child(n+3){margin-top:14px}.cd-class{padding:0 8px 6px}.cd-row{grid-template-columns:25px minmax(42px,1fr) max-content;column-gap:6px}.cd-brand,.cd-mark,.cd-brand img{width:23px;height:23px}.cd-name{font-size:11px}.cd-numbers b{font-size:11px}}
    </style>
    """
    st.markdown(board_css + "<div class='cd-scroll'><div class='cd-board'>" + "".join(board_columns) + "</div></div>", unsafe_allow_html=True)
    if not quotes:
        st.error("Nenhuma cotação disponível nas fontes consultadas.")
    if provider_issues:
        with st.expander("Avisos das fontes"):
            for provider, message in provider_issues.items():
                st.caption(f"{provider}: {message}")


def _plot_rentabilidade(resultados: list, acumulado: list):
    """Wrapper legado — mantido para compatibilidade."""
    df_tmp = pd.DataFrame({"resultado": resultados})
    _plot_rentabilidade_df(df_tmp)


# Navegação na Barra Lateral

@st.fragment(run_every=30)
def sidebar_news():
    if "sidebar_news_translate" not in st.session_state:
        st.session_state.sidebar_news_translate = False
    if "sidebar_news_refresh_nonce" not in st.session_state:
        st.session_state.sidebar_news_refresh_nonce = 0
    if "sidebar_news_zoom" not in st.session_state:
        st.session_state.sidebar_news_zoom = 1.0
    if "bb_translation_cache" not in st.session_state:
        st.session_state.bb_translation_cache = {}
    if "sidebar_news_history" not in st.session_state:
        st.session_state.sidebar_news_history = []

    refresh_col, translate_col, zoom_out_col, zoom_in_col = st.columns([1.35, 1.35, 0.55, 0.55])
    with refresh_col:
        if st.button("Atualizar", use_container_width=True, key="sidebar_news_refresh"):
            load_bloomberg_news_feed.clear()
            st.session_state.sidebar_news_refresh_nonce += 1
    with translate_col:
        translate_label = "Ver EN" if st.session_state.sidebar_news_translate else "Traduzir"
        if st.button(translate_label, use_container_width=True, key="sidebar_news_translate_btn"):
            st.session_state.sidebar_news_translate = not st.session_state.sidebar_news_translate
    with zoom_out_col:
        if st.button("-", use_container_width=True, key="sidebar_news_zoom_out", help="Diminuir fonte do feed NEWS"):
            st.session_state.sidebar_news_zoom = max(0.85, round(st.session_state.sidebar_news_zoom - 0.1, 2))
    with zoom_in_col:
        if st.button("+", use_container_width=True, key="sidebar_news_zoom_in", help="Aumentar fonte do feed NEWS"):
            st.session_state.sidebar_news_zoom = min(1.45, round(st.session_state.sidebar_news_zoom + 0.1, 2))

    news_list, news_sources, news_warnings, feed_loaded_at = load_bloomberg_news_feed(
        st.session_state.sidebar_news_refresh_nonce
    )
    if news_list:
        st.session_state.sidebar_news_history = news_list[:10]
    elif st.session_state.sidebar_news_history:
        news_list = st.session_state.sidebar_news_history
        news_warnings = ["Fonte ao vivo carregando; exibindo historico da sessao."]
    if not news_list:
        st.info("Carregando noticias...")
        return

    def esc(value) -> str:
        return html.escape(str(value or ""), quote=True)

    def translate_sidebar_item(item: dict) -> dict:
        translated_item = dict(item)
        title_original = item.get("title_en") or item.get("title") or item.get("title_pt") or ""
        summary_original = item.get("summary") or item.get("description") or ""
        try:
            from execution.fetch_financial_juice import translate_text_google
            cache = st.session_state.bb_translation_cache
            if title_original:
                title_key = f"title::{title_original}"
                if title_key not in cache:
                    cache[title_key] = translate_text_google(title_original)
                translated_item["title_pt"] = cache[title_key]
            if summary_original and summary_original != title_original:
                summary_key = f"summary::{summary_original}"
                if summary_key not in cache:
                    cache[summary_key] = translate_text_google(summary_original)
                translated_item["summary_pt"] = cache[summary_key]
        except Exception:
            try:
                from execution.fetch_financial_juice import ensure_portuguese_fields
                ensure_portuguese_fields(translated_item)
            except Exception:
                pass
        return translated_item

    def news_text(item) -> str:
        return f"{item.get('title_en', '')} {item.get('title_pt', '')} {item.get('summary', '')}".lower()

    def compact_impact(item):
        text = news_text(item)
        source = str(item.get("source", "")).lower()
        score = 0
        rules = [
            (5, ["fed", "fomc", "powell", "ecb", "boj", "boe", "copom", "bcb", "interest rate", "juros"]),
            (5, ["cpi", "pce", "ppi", "inflation", "inflacao", "inflação"]),
            (4, ["treasury", "treasuries", "yield", "yields", "dxy", "dollar", "oil", "crude", "brent", "wti"]),
            (4, ["payroll", "jobs", "jobless", "gdp", "retail sales", "pmi", "ism"]),
            (4, ["iran", "israel", "china", "russia", "war", "guerra", "sanctions", "ataque"]),
            (3, ["s&p", "nasdaq", "dow", "stocks", "futuros", "bitcoin", "crypto"]),
        ]
        for weight, keywords in rules:
            if any(keyword in text for keyword in keywords):
                score += weight
        if any(word in text for word in ["breaking", "urgent", "alert", "unexpected", "surprise", "beats estimates", "misses estimates", "above expectations", "below expectations"]):
            score += 3
        if any(name in source for name in ["financial", "reuters", "bloomberg", "cnbc"]):
            score += 1
        if score >= 12:
            return "URGENTE", "#FF2D20"
        if score >= 8:
            return "ALTO", "#FF4B4B"
        if score >= 4:
            return "MEDIO", "#FF9800"
        return "BAIXO", "#94A3B8"

    ranking_now = datetime.now(timezone.utc).timestamp()

    def sort_key(item):
        impact_label, _ = compact_impact(item)
        impact_rank = {"URGENTE": 3, "ALTO": 2, "MEDIO": 1, "BAIXO": 0}
        try:
            age_hours = max(0.0, (ranking_now - float(item.get("timestamp") or 0)) / 3600)
        except Exception:
            age_hours = 24 * 365
        freshness = 80 * math.exp(-age_hours / 4)
        return (-(freshness + impact_rank.get(impact_label, 0) * 7), -(item.get("timestamp") or 0))

    filtered = sorted(news_list, key=sort_key)[:10]
    translate_enabled = bool(st.session_state.get("sidebar_news_translate", False))
    if translate_enabled:
        with st.spinner("Traduzindo..."):
            filtered = [translate_sidebar_item(item) for item in filtered]
    zoom = float(st.session_state.get("sidebar_news_zoom", 1.0))
    meta_font = 0.68 * zoom
    badge_font = 0.62 * zoom
    title_font = 0.78 * zoom
    line_height = max(1.25, 1.35 * zoom)
    st.markdown(
        f"<div style='text-align:right; font-size:0.65rem; color:#666; margin-bottom:10px;'>NEWS: {esc(feed_loaded_at)} | {len(news_list)} itens | {'PT-BR' if translate_enabled else 'EN'} | Zoom {zoom:.1f}x</div>",
        unsafe_allow_html=True,
    )
    for item in filtered:
        if translate_enabled:
            title_raw = item.get("title_pt") or item.get("title_en") or item.get("title") or "---"
        else:
            title_raw = item.get("title_en") or item.get("title") or item.get("title_pt") or "---"
        title = esc(title_raw)
        published_label, age_label = _news_published_label(item.get("timestamp"))
        published = esc(published_label)
        age = esc(age_label)
        source = esc(item.get("source", "Financial Juice"))
        link = safe_external_url(item.get("link"))
        impact_label, impact_color = compact_impact(item)
        st.markdown(
            f'''
            <div style="border-bottom:1px solid #1f2937; padding:9px 0;">
                <div style="display:flex; justify-content:space-between; gap:8px; align-items:center;">
                    <span style="font-size:{meta_font:.2f}rem; color:#94A3B8;">{published} | <strong style="color:#CBD5E1;">{age}</strong> | {source}</span>
                    <span style="font-size:{badge_font:.2f}rem; color:{impact_color}; border:1px solid {impact_color}66; border-radius:4px; padding:1px 5px; font-weight:900;">{impact_label}</span>
                </div>
                <a href="{link}" target="_blank" rel="noopener noreferrer" style="display:block; color:#E5E7EB; text-decoration:none; font-size:{title_font:.2f}rem; line-height:{line_height:.2f}; font-weight:700; margin-top:4px;">{title}</a>
            </div>
            ''',
            unsafe_allow_html=True,
        )

    for warning in news_warnings[:1]:
        st.caption(warning)


@st.cache_data(ttl=60, show_spinner=False)
def get_sidebar_clock_calendar_events():
    calendar_data = fetch_app_state_cached("calendario_economico")
    if not calendar_data:
        for path in (
            os.path.join(os.path.dirname(__file__), "calendario_economico.json"),
            os.path.join(os.path.dirname(__file__), "execution", "calendario_economico.json"),
        ):
            try:
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8") as calendar_file:
                        calendar_data = json.load(calendar_file)
                    if calendar_data:
                        break
            except Exception:
                continue
    from execution.market_clock import select_upcoming_calendar_events

    events = select_upcoming_calendar_events(calendar_data, limit=12)
    for event in events:
        event["event"] = html.escape(event["event"], quote=True)
        event["icon"] = html.escape(event["icon"], quote=True)
        event["impact_label"] = {"HIGH": "ALTO", "MEDIUM": "MÉDIO", "LOW": "BAIXO"}[event["impact"]]
    return events


def sidebar_clock():
    from execution.market_clock import MARKET_SESSION_SCHEDULES

    calendar_json = json.dumps(get_sidebar_clock_calendar_events(), ensure_ascii=False)
    calendar_json = calendar_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    sessions_json = json.dumps(MARKET_SESSION_SCHEDULES, ensure_ascii=False)
    clock_html = """
        <div class="clock-card">
          <div class="clock-top">
            <span>Horario Brasilia</span>
            <i></i>
          </div>
          <div id="tts-clock-time" class="clock-time">--:--:--</div>
          <div id="tts-clock-date" class="clock-date">--</div>
          <div class="clock-session-wrap">
            <div class="clock-session-label">Sessões agora</div>
            <div id="tts-clock-sessions" class="clock-session-list"></div>
          </div>
          <div id="tts-clock-events" class="clock-events"></div>
        </div>
        <style>
          html, body { margin:0; padding:0; background:transparent; overflow:hidden; font-family:Inter, "Segoe UI", Arial, sans-serif; }
          .clock-card {
            box-sizing:border-box;
            width:100%;
            border:1px solid rgba(51,65,85,.95);
            border-radius:8px;
            padding:12px 13px;
            background:linear-gradient(135deg, rgba(15,23,42,.98), rgba(2,8,23,.98));
            box-shadow:inset 0 1px 0 rgba(148,163,184,.10), 0 10px 24px rgba(0,0,0,.22);
          }
          .clock-top { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:7px; }
          .clock-top span { color:#94A3B8; font-size:.68rem; font-weight:900; letter-spacing:.08em; text-transform:uppercase; }
          .clock-top i { width:8px; height:8px; border-radius:999px; background:#22C55E; box-shadow:0 0 12px rgba(34,197,94,.9); display:inline-block; }
          .clock-time { color:#F8FAFC; font-size:2.28rem; line-height:.98; font-weight:950; letter-spacing:.02em; font-variant-numeric:tabular-nums; }
          .clock-date { color:#38BDF8; font-size:.78rem; font-weight:800; margin-top:7px; }
          .clock-session-wrap { margin-top:8px; }
          .clock-session-label { color:#94A3B8; font-size:.57rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase; margin-bottom:4px; }
          .clock-session-list { display:flex; flex-wrap:wrap; gap:4px; min-height:19px; }
          .clock-session-pill { display:inline-flex; align-items:center; gap:4px; border:1px solid rgba(56,189,248,.34); border-radius:4px; padding:3px 5px; background:rgba(8,47,73,.34); color:#7DD3FC; font-size:.59rem; line-height:1; font-weight:900; white-space:nowrap; }
          .clock-session-pill i { width:5px; height:5px; border-radius:50%; background:currentColor; display:inline-block; }
          .clock-session-pill.empty { color:#94A3B8; border-color:rgba(100,116,139,.35); background:rgba(15,23,42,.45); }
          .clock-events { border-top:1px solid rgba(51,65,85,.80); margin-top:10px; padding-top:5px; }
          .clock-event { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:6px 7px; border-radius:6px; margin-top:6px; border:1px solid rgba(51,65,85,.70); background:rgba(15,23,42,.45); }
          .clock-event-main { min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
          .clock-event-time { color:#F8FAFC; font-size:.76rem; font-weight:950; font-variant-numeric:tabular-nums; }
          .clock-event-label { color:#CBD5E1; font-size:.70rem; font-weight:800; margin-left:5px; }
          .clock-event-status { font-size:.60rem; font-weight:950; letter-spacing:.04em; }
          .clock-calendar-head { color:#94A3B8; font-size:.58rem; font-weight:900; letter-spacing:.06em; margin:9px 2px 4px; text-transform:uppercase; }
          .clock-calendar { display:flex; align-items:center; justify-content:space-between; gap:7px; border:1px solid rgba(56,189,248,.30); border-left:3px solid #38BDF8; border-radius:6px; padding:6px 7px; background:rgba(8,47,73,.24); }
          .clock-calendar-main { min-width:0; flex:1; }
          .clock-calendar-meta { color:#7DD3FC; font-size:.61rem; font-weight:900; margin-left:5px; }
          .clock-calendar-name { display:block; color:#E2E8F0; font-size:.66rem; line-height:1.2; font-weight:750; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; margin-top:3px; }
          .clock-calendar-countdown { color:#38BDF8; font-size:.59rem; font-weight:950; white-space:nowrap; }
        </style>
        <script>
          const tz = "America/Sao_Paulo";
          const calendarEvents = __CLOCK_CALENDAR_EVENTS__;
          const marketSessions = __MARKET_SESSION_SCHEDULES__;
          const sessions = [
            { time: "09:00", label: "Abertura BR" },
            { time: "10:00", label: "Abertura acoes BR" },
            { time: "10:30", label: "Abertura NY" }
          ];
          const timeFmt = new Intl.DateTimeFormat("pt-BR", { timeZone: tz, hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
          const dateFmt = new Intl.DateTimeFormat("pt-BR", { timeZone: tz, weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
          function partsInSaoPaulo(date) {
            const parts = new Intl.DateTimeFormat("en-CA", {
              timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
              hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false
            }).formatToParts(date).reduce((acc, part) => {
              acc[part.type] = part.value;
              return acc;
            }, {});
            return {
              y: Number(parts.year), m: Number(parts.month), d: Number(parts.day),
              hour: Number(parts.hour), minute: Number(parts.minute), second: Number(parts.second)
            };
          }
          function minutesNow(p) { return p.hour * 60 + p.minute + p.second / 60; }
          function minutesOf(value) {
            const [h, m] = value.split(":").map(Number);
            return h * 60 + m;
          }
          function styleFor(status) {
            if (status === "AGORA") return { color:"#22C55E", bg:"rgba(34,197,94,.12)", border:"rgba(34,197,94,.50)" };
            if (status === "PROX") return { color:"#F59E0B", bg:"rgba(245,158,11,.12)", border:"rgba(245,158,11,.45)" };
            if (status === "HOJE") return { color:"#38BDF8", bg:"rgba(56,189,248,.08)", border:"rgba(56,189,248,.28)" };
            return { color:"#64748B", bg:"rgba(15,23,42,.45)", border:"rgba(51,65,85,.70)" };
          }
          function getActiveMarketSessions(now) {
            const active = new Map();
            for (const session of marketSessions) {
              const parts = new Intl.DateTimeFormat("en-GB", {
                timeZone: session.timezone, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
              }).formatToParts(now).reduce((acc, part) => {
                acc[part.type] = part.value;
                return acc;
              }, {});
              if (parts.weekday === "Sat" || parts.weekday === "Sun") continue;
              const minute = Number(parts.hour) * 60 + Number(parts.minute);
              const [openHour, openMinute] = session.open.split(":").map(Number);
              const [closeHour, closeMinute] = session.close.split(":").map(Number);
              if (minute < openHour * 60 + openMinute || minute >= closeHour * 60 + closeMinute) continue;
              if (!active.has(session.region)) active.set(session.region, []);
              active.get(session.region).push(session.market);
            }
            return active;
          }
          function renderCurrentSessions(now) {
            const active = getActiveMarketSessions(now);
            if (!active.size) return `<span class="clock-session-pill empty">ENTRE SESSÕES</span>`;
            const colors = { "ÁSIA":"#C084FC", "EUROPA":"#38BDF8", "NOVA YORK":"#34D399", "BRASIL":"#FBBF24" };
            return Array.from(active.entries()).map(([region, markets]) =>
              `<span class="clock-session-pill" style="color:${colors[region] || "#7DD3FC"};border-color:${colors[region] || "#7DD3FC"}66;" title="${markets.join(", ")} · janela regular, sem ajuste de feriados"><i></i>${region}</span>`
            ).join("");
          }
          function renderNextCalendarEvent(now) {
            const next = calendarEvents.find((item) => item.timestamp * 1000 >= now.getTime());
            if (!next) return `<div class="clock-calendar"><span class="clock-calendar-name">Sem próximos eventos no calendário</span></div>`;
            const eventDate = new Date(next.timestamp * 1000);
            const diff = Math.max(0, eventDate.getTime() - now.getTime());
            let countdown;
            if (diff < 60000) countdown = "AGORA";
            else if (diff < 3600000) countdown = `EM ${Math.ceil(diff / 60000)} MIN`;
            else if (diff < 86400000) {
              const hours = Math.floor(diff / 3600000);
              const minutes = Math.floor((diff % 3600000) / 60000);
              countdown = `EM ${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`;
            } else {
              const dayMonth = new Intl.DateTimeFormat("pt-BR", { timeZone: tz, day: "2-digit", month: "2-digit" }).format(eventDate);
              countdown = `${dayMonth} ${next.time}`;
            }
            const impactColor = next.impact === "HIGH" ? "#F87171" : (next.impact === "MEDIUM" ? "#FBBF24" : "#7DD3FC");
            return `<div class="clock-calendar" style="border-left-color:${impactColor};">
              <div class="clock-calendar-main">
                <span class="clock-event-time">${next.time}</span><span class="clock-calendar-meta">${next.currency} · ${next.impact_label}</span>
                <span class="clock-calendar-name">${next.icon ? next.icon + " " : ""}${next.event}</span>
              </div>
              <span class="clock-calendar-countdown" style="color:${impactColor};">${countdown}</span>
            </div>`;
          }
          function renderEvents(nowMin) {
            let nextIndex = sessions.findIndex((item) => minutesOf(item.time) > nowMin);
            return sessions.map((item, index) => {
              const eventMin = minutesOf(item.time);
              const diff = nowMin - eventMin;
              let status = "HOJE";
              if (diff >= 0 && diff < 30) status = "AGORA";
              else if (diff >= 30) status = "OK";
              else if (index === nextIndex) status = "PROX";
              const st = styleFor(status);
              return `<div class="clock-event" style="border-color:${st.border}; background:${st.bg};">
                <div class="clock-event-main"><span class="clock-event-time">${item.time}</span><span class="clock-event-label">${item.label}</span></div>
                <span class="clock-event-status" style="color:${st.color};">${status}</span>
              </div>`;
            }).join("");
          }
          function renderClockEvents(nowMin, now) {
            return renderEvents(nowMin) + `<div class="clock-calendar-head">Próximo evento econômico</div>` + renderNextCalendarEvent(now);
          }
          function tickClock() {
            const now = new Date();
            const p = partsInSaoPaulo(now);
            document.getElementById("tts-clock-time").textContent = timeFmt.format(now);
            document.getElementById("tts-clock-date").textContent = dateFmt.format(now).replace(".", "");
            document.getElementById("tts-clock-sessions").innerHTML = renderCurrentSessions(now);
            document.getElementById("tts-clock-events").innerHTML = renderClockEvents(minutesNow(p), now);
          }
          tickClock();
          setInterval(tickClock, 1000);
        </script>
        """
    clock_html = clock_html.replace("__CLOCK_CALENDAR_EVENTS__", calendar_json)
    clock_html = clock_html.replace("__MARKET_SESSION_SCHEDULES__", sessions_json)
    components.html(clock_html, height=380)

auth_user = require_authenticated_user()
auth_persistence_warning = st.session_state.pop("auth_persistence_warning", None)
if auth_persistence_warning:
    st.warning(auth_persistence_warning)
auth_role = st.session_state.get("auth_role", "member")
auth_role_label = "Acesso publico" if not AUTH_REQUIRED else ("Administrador" if auth_role == "admin" else "Membro")
post_auth_loading_placeholder = start_post_auth_loading()


with st.sidebar:
    logo_path = os.path.join(os.path.dirname(__file__), "assets", "trading_strategy_logo.png")
    if os.path.exists(logo_path):
        st.image(logo_path, use_container_width=True)
        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    st.markdown(
        f"""
            <div style="border:1px solid #263244; border-radius:8px; padding:10px 11px; background:#0B1220; margin-bottom:12px;">
                <div style="color:#94A3B8; font-size:.68rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase;">Acesso</div>
                <div style="color:#F8FAFC; font-size:.78rem; font-weight:800; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">{"Dashboard liberado" if not AUTH_REQUIRED else html.escape(_auth_user_email(auth_user))}</div>
                <div style="color:#38BDF8; font-size:.70rem; font-weight:900; margin-top:4px;">{html.escape(auth_role_label)}</div>
            </div>
        """,
        unsafe_allow_html=True,
    )
    if AUTH_REQUIRED and st.button("Sair", use_container_width=True, key="auth_logout_btn"):
        try:
            auth_client = st.session_state.get("auth_client")
            if auth_client:
                auth_client.auth.sign_out()
        except Exception:
            pass
        _delete_auth_cookie()
        _clear_auth_session()
        _auth_rerun()
    st.markdown("### 🧭 Navegação")
    all_pages = ["📊 Resumo", "📉 Terminal de Trading", "🇧🇷 Terminal B3", "Gama", "🌎 Terminal Global", "FX COMMAND CENTER", "MONITOR MACRO", "🛢️ Petróleo", "🇧🇷 MONITOR BR", "RENDAFIXABR", "Crypto Terminal", "CRIPTODASH", "📺 Terminal Bloomberg", "📰 Market Report", "Market Moving", "WATCHLIST", "WATCHLIST QUANT", "Volatilidade", "📊 Gráficos Avançados", "⚖️ Painel de Correlação", "🛡️ Gestão de Risco", "⚙️ Painel de Controle"]
    allowed_pages = pages_for_user(_auth_user_email(auth_user), all_pages)
    default_page = "📊 Resumo" if "📊 Resumo" in allowed_pages else "🌎 Terminal Global" if "🌎 Terminal Global" in allowed_pages else allowed_pages[0]
    nav_key = "main_page_navigation"
    if st.session_state.get(nav_key) not in allowed_pages:
        st.session_state[nav_key] = default_page

    navigation_groups = {
        "INÍCIO": ["📊 Resumo"],
        "TERMINAIS": [
            "🌎 Terminal Global", "🇧🇷 Terminal B3", "📉 Terminal de Trading",
            "FX COMMAND CENTER", "Crypto Terminal", "CRIPTODASH", "📺 Terminal Bloomberg",
        ],
        "MACRO": [
            "MONITOR MACRO", "🛢️ Petróleo", "🇧🇷 MONITOR BR", "RENDAFIXABR",
            "📰 Market Report", "Market Moving",
        ],
        "ANÁLISE": [
            "WATCHLIST", "WATCHLIST QUANT", "Volatilidade", "📊 Gráficos Avançados",
            "⚖️ Painel de Correlação",
        ],
        "GESTÃO": ["Gama", "🛡️ Gestão de Risco", "⚙️ Painel de Controle"],
    }
    def select_navigation_page(selected_page):
        st.session_state[nav_key] = selected_page

    st.markdown(
        """
        <style>
        .nav-category-title {
            margin: 10px 0 3px;
            padding: 0 2px 4px;
            border-bottom: 1px solid rgba(148,163,184,.18);
            color: #94A3B8;
            font-size: .64rem;
            font-weight: 800;
            letter-spacing: .04em;
            text-transform: uppercase;
        }
        div[class*="st-key-nav_page_"] button {
            height: 1.8rem;
            min-height: 1.8rem;
            justify-content: flex-start;
            padding: .15rem .45rem;
            border-radius: 4px;
            box-shadow: none;
            font-size: .76rem;
        }
        div[class*="st-key-nav_page_"] button[kind="secondary"] {
            border-color: transparent;
            background: transparent;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    for group_name, group_pages in navigation_groups.items():
        visible_pages = [item for item in group_pages if item in allowed_pages]
        if not visible_pages:
            continue
        st.markdown(f'<div class="nav-category-title">{group_name}</div>', unsafe_allow_html=True)
        for item in visible_pages:
            st.button(
                item,
                key=f"nav_page_{all_pages.index(item)}",
                type="primary" if st.session_state[nav_key] == item else "secondary",
                use_container_width=True,
                on_click=select_navigation_page,
                args=(item,),
            )
    page = st.session_state[nav_key]
    page = enforce_page_access(page, _auth_user_email(auth_user), all_pages, default_page)
    sidebar_clock()
    
    st.markdown("---")
    
    sidebar_panel = st.radio(
        "Painel lateral",
        ["Mercados", "Calendário", "News"],
        horizontal=True,
        label_visibility="collapsed",
        key="sidebar_panel",
    )
    if sidebar_panel == "Mercados":
        sidebar_mercados()
    elif sidebar_panel == "Calendário":
        sidebar_calendario()
    else:
        sidebar_news()

# Roteamento de Páginas
if page == "📊 Resumo":
    pagina_resumo()
elif page == "📉 Terminal de Trading":
    pagina_terminal()
elif page == "🇧🇷 Terminal B3":
    pagina_terminal_b3()
elif page == "Gama":
    pagina_gama()
elif page == "🌎 Terminal Global":
    pagina_terminal_global()
elif page == "FX COMMAND CENTER":
    render_fx_command_center()
elif page == "MONITOR MACRO":
    pagina_monitor_macro()
elif page == "🛢️ Petróleo":
    pagina_petroleo()
elif page == "🇧🇷 MONITOR BR":
    pagina_monitor_br()
elif page == "RENDAFIXABR":
    pagina_renda_fixa_br()
elif page == "Crypto Terminal":
    pagina_crypto_terminal()
elif page == "CRIPTODASH":
    pagina_cryptodash()
elif page == "📺 Terminal Bloomberg":
    pagina_terminal_bloomberg()
elif page == "📰 Market Report":
    pagina_market_report()
elif page == "Market Moving":
    pagina_market_moving()
elif page == "WATCHLIST":
    pagina_watchlist()
elif page == "WATCHLIST QUANT":
    pagina_watchlist_quant()
elif page == "Volatilidade":
    from execution.volatility_page import pagina_volatilidade
    pagina_volatilidade()
elif page == "📊 Gráficos Avançados":
    pagina_graficos()
elif page == "⚖️ Painel de Correlação":
    pagina_correlacao()
elif page == "🛡️ Gestão de Risco":
    pagina_gestao_risco()
elif page == "⚙️ Painel de Controle":
    pagina_painel_controle()

stop_post_auth_loading(post_auth_loading_placeholder)
render_high_impact_news_ticker()



