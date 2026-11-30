import time
import hashlib
import random
import numpy as np
import xgboost as xgb
from api_service import get_nba_real_dataset

MAPEO_NBA = {
    "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
    "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
    "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
    "LA Clippers": "LAC", "Los Angeles Lakers": "LAL", "Memphis Grizzlies": "MEM",
    "Miami Heat": "MIA", "Milwaukee Bucks": "MIL", "Minnesota Timberwolves": "MIN",
    "New Orleans Pelicans": "NOP", "New York Knicks": "NYK", "Oklahoma City Thunder": "OKC",
    "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX",
    "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC", "San Antonio Spurs": "SAS",
    "Toronto Raptors": "TOR", "Utah Jazz": "UTA", "Washington Wizards": "WAS"
}

_CACHE_XGB_NBA = {"time": 0, "model": None}


def _prob_implicita_sin_vig(cuota_a: float, cuota_b: float) -> tuple:
    """Extrae la probabilidad justa del mercado eliminando el margen (vig) de la casa."""
    if cuota_a <= 1.01 or cuota_b <= 1.01:
        return 0.5, 0.5
    inv_a = 1.0 / cuota_a
    inv_b = 1.0 / cuota_b
    suma = inv_a + inv_b
    return (inv_a / suma), (inv_b / suma)


def _calibrar_contra_mercado(prob_modelo: float, prob_mercado: float, peso_modelo: float = 0.70) -> float:
    """
    Calibración Bayesiana: combina la proyección propia con la eficiencia del mercado
    para evitar sobreconfianza cuando hay noticias o bajas de última hora.
    """
    prob_ajustada = (prob_modelo * peso_modelo) + (prob_mercado * (1.0 - peso_modelo))
    return max(0.03, min(0.97, prob_ajustada))


def _construir_features_nba(s_loc: dict, s_vis: dict, media_liga_rtg: float) -> list:
    ortg_loc = (s_loc["home_ortg"] * 0.65) + (s_loc.get("recent_ortg", s_loc["ortg"]) * 0.35)
    ortg_vis = (s_vis["road_ortg"] * 0.65) + (s_vis.get("recent_ortg", s_vis["ortg"]) * 0.35)
    drtg_loc = (s_loc["home_drtg"] * 0.65) + (s_loc.get("recent_drtg", s_loc["drtg"]) * 0.35)
    drtg_vis = (s_vis["road_drtg"] * 0.65) + (s_vis.get("recent_drtg", s_vis["drtg"]) * 0.35)

    diff_ortg = (ortg_loc - ortg_vis) / max(10.0, media_liga_rtg)
    diff_drtg = (drtg_vis - drtg_loc) / max(10.0, media_liga_rtg)
    diff_efg = (s_loc["efg_pct"] - s_vis["efg_pct"]) / 10.0
    diff_ts = (s_loc["ts_pct"] - s_vis["ts_pct"]) / 10.0
    diff_elo = ((s_loc.get("elo", 1500.0) + 45.0) - s_vis.get("elo", 1500.0)) / 100.0
    diff_win = s_loc["win_pct"] - s_vis["win_pct"]
    return [diff_ortg, diff_drtg, diff_efg, diff_ts, diff_elo, diff_win]


def _obtener_modelo_xgb_real_nba(dataset: dict):
    ahora = time.time()
    if _CACHE_XGB_NBA["model"] is not None and (ahora - _CACHE_XGB_NBA["time"] < 21600):
        return _CACHE_XGB_NBA["model"]

    equipos = dataset.get("equipos", {})
    partidos = dataset.get("partidos", [])
    if len(partidos) < 25 or not equipos:
        return None

    media_liga_rtg = sum(e["ortg"] for e in equipos.values()) / len(equipos)
    X_rows, y_rows = [], []

    for p in partidos:
        s_loc = equipos.get(p["home"])
        s_vis = equipos.get(p["away"])
        if not s_loc or not s_vis:
            continue
        X_rows.append(_construir_features_nba(s_loc, s_vis, media_liga_rtg))
        y_rows.append(p["home_win"])

    if len(X_rows) < 25:
        return None

    model = xgb.XGBClassifier(
        n_estimators=60,
        max_depth=3,
        learning_rate=0.05,
        subsample=0.8,
        reg_lambda=2.0,
        eval_metric="logloss",
        random_state=42
    )
    model.fit(np.array(X_rows), np.array(y_rows))
    _CACHE_XGB_NBA["model"] = model
    _CACHE_XGB_NBA["time"] = ahora
    return model


def simular_partido_nba(
    local: str,
    visitante: str,
    c_ml_loc: float,
    c_ml_vis: float,
    l_spread_loc: float,
    c_spread_loc: float,
    l_spread_vis: float,
    c_spread_vis: float,
    l_total: float,
    c_over: float,
    c_under: float,
    iteraciones: int = 25000
):
    abbr_loc = MAPEO_NBA.get(local, "BOS")
    abbr_vis = MAPEO_NBA.get(visitante, "NYK")

    dataset = get_nba_real_dataset()
    equipos = dataset.get("equipos", {})
    partidos_hist = dataset.get("partidos", [])
    es_playoffs = bool(dataset.get("es_playoffs", False))

    if equipos:
        media_liga_rtg = sum(e["ortg"] for e in equipos.values()) / len(equipos)
        media_liga_pace = sum(e["pace"] for e in equipos.values()) / len(equipos)
    else:
        media_liga_rtg = 114.0
        media_liga_pace = 99.0

    s_loc = equipos.get(abbr_loc, {
        "gp": 10, "pf_pg": media_liga_rtg, "pa_pg": media_liga_rtg, "win_pct": 0.5,
        "std_pts": 11.5, "pace": media_liga_pace,
        "ortg": media_liga_rtg, "drtg": media_liga_rtg,
        "recent_ortg": media_liga_rtg, "recent_drtg": media_liga_rtg,
        "home_ortg": media_liga_rtg, "home_drtg": media_liga_rtg,
        "road_ortg": media_liga_rtg, "road_drtg": media_liga_rtg,
        "efg_pct": 54.0, "ts_pct": 57.5, "elo": 1500.0,
        "jugo_ayer": False, "ajuste_pts_bajas": 0.0, "bajas_texto": "Sin bajas clave"
    })
    s_vis = equipos.get(abbr_vis, {
        "gp": 10, "pf_pg": media_liga_rtg, "pa_pg": media_liga_rtg, "win_pct": 0.5,
        "std_pts": 11.5, "pace": media_liga_pace,
        "ortg": media_liga_rtg, "drtg": media_liga_rtg,
        "recent_ortg": media_liga_rtg, "recent_drtg": media_liga_rtg,
        "home_ortg": media_liga_rtg, "home_drtg": media_liga_rtg,
        "road_ortg": media_liga_rtg, "road_drtg": media_liga_rtg,
        "efg_pct": 54.0, "ts_pct": 57.5, "elo": 1500.0,
        "jugo_ayer": False, "ajuste_pts_bajas": 0.0, "bajas_texto": "Sin bajas clave"
    })

    # 1. Ritmo esperado: en Playoffs el juego en media cancha desacelera ~3.5% automáticamente
    pace_puro = s_loc["pace"] + s_vis["pace"] - media_liga_pace
    pace_base = (pace_puro * 0.80) + (media_liga_pace * 0.20)
    if es_playoffs:
        pace_base *= 0.965
    pace_estimado = round(pace_base, 1)

    # 2. Eficiencia Ofensiva/Defensiva adaptativa (Temporada + Forma Reciente L10 + Local/Visita)
    # En Playoffs el peso de la forma reciente sube al 65% por rotación corta y ajustes tácticos
    w_reciente = 0.65 if es_playoffs else 0.42
    w_anual = 1.0 - w_reciente

    w_split_loc = min(0.32, s_loc.get("gp", 10) / 75.0)
    w_split_vis = min(0.32, s_vis.get("gp", 10) / 75.0)

    ortg_base_loc = (s_loc.get("recent_ortg", s_loc["ortg"]) * w_reciente) + (s_loc["ortg"] * w_anual)
    drtg_base_loc = (s_loc.get("recent_drtg", s_loc["drtg"]) * w_reciente) + (s_loc["drtg"] * w_anual)

    ortg_base_vis = (s_vis.get("recent_ortg", s_vis["ortg"]) * w_reciente) + (s_vis["ortg"] * w_anual)
    drtg_base_vis = (s_vis.get("recent_drtg", s_vis["drtg"]) * w_reciente) + (s_vis["drtg"] * w_anual)

    ortg_loc_mix = (s_loc["home_ortg"] * w_split_loc) + (ortg_base_loc * (1.0 - w_split_loc))
    drtg_vis_mix = (s_vis["road_drtg"] * w_split_vis) + (drtg_base_vis * (1.0 - w_split_vis))
    ortg_esp_loc = ortg_loc_mix + drtg_vis_mix - media_liga_rtg

    ortg_vis_mix = (s_vis["road_ortg"] * w_split_vis) + (ortg_base_vis * (1.0 - w_split_vis))
    drtg_loc_mix = (s_loc["home_drtg"] * w_split_loc) + (drtg_base_loc * (1.0 - w_split_loc))
    ortg_esp_vis = ortg_vis_mix + drtg_loc_mix - media_liga_rtg

    # 3. Ajuste real por fatiga Back-to-Back (anulado en Playoffs) y por bajas oficiales en ESPN
    fatiga_loc = -1.6 if (s_loc.get("jugo_ayer") and not es_playoffs) else 0.0
    fatiga_vis = -2.2 if (s_vis.get("jugo_ayer") and not es_playoffs) else 0.0
    bajas_loc = float(s_loc.get("ajuste_pts_bajas", 0.0))
    bajas_vis = float(s_vis.get("ajuste_pts_bajas", 0.0))

    pace_ajustado = max(90.0, pace_estimado + ((bajas_loc + bajas_vis) * 0.12))

    pts_loc = max(82.0, (ortg_esp_loc * (pace_ajustado / 100.0)) + fatiga_loc + bajas_loc)
    pts_vis = max(82.0, (ortg_esp_vis * (pace_ajustado / 100.0)) + fatiga_vis + bajas_vis)

    pts_esperados_loc = round(pts_loc, 1)
    pts_esperados_vis = round(pts_vis, 1)
    total_esperado = round(pts_esperados_loc + pts_esperados_vis, 1)

    # 4. Predicción XGBoost entrenada con partidos históricos reales
    modelo_xgb = _obtener_modelo_xgb_real_nba(dataset)
    if modelo_xgb is not None:
        vec = np.array([_construir_features_nba(s_loc, s_vis, media_liga_rtg)])
        prob_xgb_loc = float(modelo_xgb.predict_proba(vec)[0][1])
    else:
        prob_xgb_loc = 0.5

    # 5. Simulación Monte Carlo (25,000 iteraciones) con varianza ajustada a etapa (Regular vs Playoffs)
    factor_std_etapa = 0.90 if es_playoffs else 1.0
    std_loc = max(9.5, float(s_loc["std_pts"]) * factor_std_etapa)
    std_vis = max(9.5, float(s_vis["std_pts"]) * factor_std_etapa)

    seed_str = f"{abbr_loc}_{abbr_vis}_{l_total}_{l_spread_loc}_{l_spread_vis}_{es_playoffs}"
    seed_int = int(hashlib.md5(seed_str.encode()).hexdigest(), 16) % (10**8)
    rng = random.Random(seed_int)

    wins_loc, wins_vis = 0.0, 0.0
    covers_sp_loc, covers_sp_vis = 0.0, 0.0
    overs, unders = 0.0, 0.0

    for _ in range(iteraciones):
        factor_ritmo = rng.gauss(1.0, 0.044 if es_playoffs else 0.048)
        p_loc = rng.gauss(pts_loc * factor_ritmo, std_loc)
        p_vis = rng.gauss(pts_vis * factor_ritmo, std_vis)

        if abs(p_loc - p_vis) <= 1.2:
            if rng.random() < prob_xgb_loc:
                p_loc += 8.5
                p_vis += 5.5
            else:
                p_vis += 8.5
                p_loc += 5.5

        if p_loc > p_vis:
            wins_loc += 1.0
        else:
            wins_vis += 1.0

        if (p_loc + l_spread_loc) > p_vis:
            covers_sp_loc += 1.0
        elif (p_loc + l_spread_loc) == p_vis:
            covers_sp_loc += 0.5

        if (p_vis + l_spread_vis) > p_loc:
            covers_sp_vis += 1.0
        elif (p_vis + l_spread_vis) == p_loc:
            covers_sp_vis += 0.5

        tot = p_loc + p_vis
        if tot > l_total:
            overs += 1.0
        elif tot < l_total:
            unders += 1.0
        else:
            overs += 0.5
            unders += 0.5

    # 6. Calibración Bayesiana contra el mercado (evita falsos +EV extremos por noticias tardías)
    sim_ml_loc = wins_loc / iteraciones
    raw_ml_loc = (sim_ml_loc * 0.72) + (prob_xgb_loc * 0.28)
    mkt_ml_loc, mkt_ml_vis = _prob_implicita_sin_vig(c_ml_loc, c_ml_vis)
    cal_ml_loc = _calibrar_contra_mercado(raw_ml_loc, mkt_ml_loc, peso_modelo=0.74)

    raw_sp_loc = covers_sp_loc / iteraciones
    raw_sp_vis = covers_sp_vis / iteraciones
    mkt_sp_loc, mkt_sp_vis = _prob_implicita_sin_vig(c_spread_loc, c_spread_vis)
    cal_sp_loc = _calibrar_contra_mercado(raw_sp_loc, mkt_sp_loc, peso_modelo=0.74)
    cal_sp_vis = _calibrar_contra_mercado(raw_sp_vis, mkt_sp_vis, peso_modelo=0.74)

    # En totales NBA aplicamos encogimiento ligeramente mayor hacia el mercado (66% modelo / 34% mercado)
    raw_over = overs / iteraciones
    raw_under = unders / iteraciones
    mkt_over, mkt_under = _prob_implicita_sin_vig(c_over, c_under)
    cal_over = _calibrar_contra_mercado(raw_over, mkt_over, peso_modelo=0.66)
    cal_under = _calibrar_contra_mercado(raw_under, mkt_under, peso_modelo=0.66)

    prob_ml_loc = round(cal_ml_loc * 100, 1)
    prob_ml_vis = round((1.0 - cal_ml_loc) * 100, 1)
    prob_sp_loc = round(cal_sp_loc * 100, 1)
    prob_sp_vis = round(cal_sp_vis * 100, 1)
    prob_over   = round(cal_over * 100, 1)
    prob_under  = round(cal_under * 100, 1)

    etapa_txt = "MODO PLAYOFFS 🏆" if es_playoffs else "Temp. Regular (L10 Adaptativo)"
    b2b_notas = []
    if s_loc.get("jugo_ayer") and not es_playoffs: b2b_notas.append(f"{abbr_loc} B2B")
    if s_vis.get("jugo_ayer") and not es_playoffs: b2b_notas.append(f"{abbr_vis} B2B")
    b2b_txt = f" | Fatiga: {', '.join(b2b_notas)}" if b2b_notas else ""
    bajas_txt = f" | Bajas {abbr_loc}: {s_loc.get('bajas_texto', 'Sin bajas')} / {abbr_vis}: {s_vis.get('bajas_texto', 'Sin bajas')}"

    return {
        "equipo_local_abbr": abbr_loc,
        "equipo_visitante_abbr": abbr_vis,
        "proyeccion_puntos": f"{pts_esperados_loc} - {pts_esperados_vis}",
        "total_puntos_proyectado": total_esperado,
        "ml_local": {"prob": prob_ml_loc},
        "ml_visitante": {"prob": prob_ml_vis},
        "spread_local": {"linea": l_spread_loc, "prob": prob_sp_loc},
        "spread_visitante": {"linea": l_spread_vis, "prob": prob_sp_vis},
        "total_over": {"linea": l_total, "prob": prob_over},
        "total_under": {"linea": l_total, "prob": prob_under},
        "resumen_explicado": (
            f"DUNK-IA [{etapa_txt}] (25k MC + Bayes Mercado): Pace ({round(pace_ajustado,1)}) + ORtg/DRtg ({round(ortg_base_loc,1)}/{round(ortg_base_vis,1)}) "
            f"+ eFG% ({s_loc['efg_pct']}%/{s_vis['efg_pct']}%) + Elo ({s_loc.get('elo',1500)}/{s_vis.get('elo',1500)}) "
            f"+ XGBoost ({len(partidos_hist)} juegos){b2b_txt}{bajas_txt}. Proy: {total_esperado} pts."
        )
    }
