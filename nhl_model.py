import time
import math
import hashlib
import random
import numpy as np
import xgboost as xgb
from api_service import get_nhl_real_dataset

MAPEO_NHL = {
    "Anaheim Ducks": "ANA", "Boston Bruins": "BOS", "Buffalo Sabres": "BUF",
    "Calgary Flames": "CGY", "Carolina Hurricanes": "CAR", "Chicago Blackhawks": "CHI",
    "Colorado Avalanche": "COL", "Columbus Blue Jackets": "CBJ", "Dallas Stars": "DAL",
    "Detroit Red Wings": "DET", "Edmonton Oilers": "EDM", "Florida Panthers": "FLA",
    "Los Angeles Kings": "LAK", "Minnesota Wild": "MIN", "Montreal Canadiens": "MTL",
    "Nashville Predators": "NSH", "New Jersey Devils": "NJD", "New York Islanders": "NYI",
    "New York Rangers": "NYR", "Ottawa Senators": "OTT", "Philadelphia Flyers": "PHI",
    "Pittsburgh Penguins": "PIT", "San Jose Sharks": "SJS", "Seattle Kraken": "SEA",
    "St. Louis Blues": "STL", "Tampa Bay Lightning": "TBL", "Toronto Maple Leafs": "TOR",
    "Utah Hockey Club": "UTA", "Vancouver Canucks": "VAN", "Vegas Golden Knights": "VGK",
    "Washington Capitals": "WSH", "Winnipeg Jets": "WPG"
}

_CACHE_XGB_NHL = {"time": 0, "model": None}


def poisson_pmf(k, lamb):
    if lamb <= 0:
        return 1.0 if k == 0 else 0.0
    return (math.exp(-lamb) * (lamb ** k)) / math.factorial(k)


def _prob_implicita_sin_vig(cuota_a: float, cuota_b: float) -> tuple:
    if cuota_a <= 1.01 or cuota_b <= 1.01:
        return 0.5, 0.5
    inv_a = 1.0 / cuota_a
    inv_b = 1.0 / cuota_b
    suma = inv_a + inv_b
    return (inv_a / suma), (inv_b / suma)


def _calibrar_contra_mercado(prob_modelo: float, prob_mercado: float, peso_modelo: float = 0.72) -> float:
    prob_ajustada = (prob_modelo * peso_modelo) + (prob_mercado * (1.0 - peso_modelo))
    return max(0.03, min(0.97, prob_ajustada))


def _construir_features_nhl(s_loc: dict, s_vis: dict, media_liga_gf: float) -> list:
    diff_xg = ((s_loc["home_gf_pg"] - s_vis["road_ga_pg"]) - (s_vis["road_gf_pg"] - s_loc["home_ga_pg"])) / max(0.5, media_liga_gf)
    diff_tiros = (s_loc["sf_pg"] - s_vis["sf_pg"]) / 30.0
    diff_sv = (s_loc["sv_pct"] - s_vis["sv_pct"]) * 100.0
    diff_esp = ((s_loc["pp_pct"] - s_vis["pk_pct"]) - (s_vis["pp_pct"] - s_loc["pk_pct"])) / 100.0
    diff_elo = ((s_loc.get("elo", 1500.0) + 30.0) - s_vis.get("elo", 1500.0)) / 100.0
    diff_l10 = s_loc["l10_pct"] - s_vis["l10_pct"]
    return [diff_xg, diff_tiros, diff_sv, diff_esp, diff_elo, diff_l10]


def _obtener_modelo_xgb_real_nhl(dataset: dict):
    ahora = time.time()
    if _CACHE_XGB_NHL["model"] is not None and (ahora - _CACHE_XGB_NHL["time"] < 21600):
        return _CACHE_XGB_NHL["model"]

    equipos = dataset.get("equipos", {})
    partidos = dataset.get("partidos", [])
    if len(partidos) < 20 or not equipos:
        return None

    media_liga_gf = sum(e["gf_pg"] for e in equipos.values()) / len(equipos)
    X_rows, y_rows = [], []

    for p in partidos:
        s_loc = equipos.get(p["home"])
        s_vis = equipos.get(p["away"])
        if not s_loc or not s_vis:
            continue
        X_rows.append(_construir_features_nhl(s_loc, s_vis, media_liga_gf))
        y_rows.append(p["home_win"])

    if len(X_rows) < 20:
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
    _CACHE_XGB_NHL["model"] = model
    _CACHE_XGB_NHL["time"] = ahora
    return model


def simular_partido_nhl(
    local: str,
    visitante: str,
    c_ml_loc: float,
    c_ml_vis: float,
    l_pl_loc: float,
    c_pl_loc: float,
    l_pl_vis: float,
    c_pl_vis: float,
    l_total: float,
    c_over: float,
    c_under: float,
    iteraciones: int = 25000
):
    abbr_loc = MAPEO_NHL.get(local, "WSH")
    abbr_vis = MAPEO_NHL.get(visitante, "PHI")

    dataset = get_nhl_real_dataset()
    equipos = dataset.get("equipos", {})
    partidos_hist = dataset.get("partidos", [])
    es_playoffs = bool(dataset.get("es_playoffs", False))

    if equipos:
        media_liga_gf = sum(e["gf_pg"] for e in equipos.values()) / len(equipos)
        media_liga_sv = sum(e["sv_pct"] for e in equipos.values()) / len(equipos)
    else:
        media_liga_gf = l_total / 2.0
        media_liga_sv = 0.903

    s_loc = equipos.get(abbr_loc, {
        "gp": 1, "gf_pg": media_liga_gf, "ga_pg": media_liga_gf, "win_pct": 0.5,
        "recent_gf_pg": media_liga_gf, "recent_ga_pg": media_liga_gf,
        "home_gf_pg": media_liga_gf, "home_ga_pg": media_liga_gf,
        "road_gf_pg": media_liga_gf, "road_ga_pg": media_liga_gf,
        "sf_pg": 30.0, "sa_pg": 30.0, "pp_pct": 21.0, "pk_pct": 80.0,
        "sv_pct": media_liga_sv, "l10_pct": 0.5, "elo": 1500.0
    })
    s_vis = equipos.get(abbr_vis, {
        "gp": 1, "gf_pg": media_liga_gf, "ga_pg": media_liga_gf, "win_pct": 0.5,
        "recent_gf_pg": media_liga_gf, "recent_ga_pg": media_liga_gf,
        "home_gf_pg": media_liga_gf, "home_ga_pg": media_liga_gf,
        "road_gf_pg": media_liga_gf, "road_ga_pg": media_liga_gf,
        "sf_pg": 30.0, "sa_pg": 30.0, "pp_pct": 21.0, "pk_pct": 80.0,
        "sv_pct": media_liga_sv, "l10_pct": 0.5, "elo": 1500.0
    })

    # 1. Base xG ponderando splits Casa/Visita + Temporada + Forma Reciente L10
    w_rec = 0.45 if es_playoffs else 0.30
    off_base_loc = (s_loc.get("recent_gf_pg", s_loc["gf_pg"]) * w_rec) + (s_loc["gf_pg"] * (1.0 - w_rec))
    def_base_loc = (s_loc.get("recent_ga_pg", s_loc["ga_pg"]) * w_rec) + (s_loc["ga_pg"] * (1.0 - w_rec))

    off_base_vis = (s_vis.get("recent_gf_pg", s_vis["gf_pg"]) * w_rec) + (s_vis["gf_pg"] * (1.0 - w_rec))
    def_base_vis = (s_vis.get("recent_ga_pg", s_vis["ga_pg"]) * w_rec) + (s_vis["ga_pg"] * (1.0 - w_rec))

    xg_off_loc = (s_loc["home_gf_pg"] * 0.50) + (off_base_loc * 0.50)
    xg_def_vis = (s_vis["road_ga_pg"] * 0.50) + (def_base_vis * 0.50)

    xg_off_vis = (s_vis["road_gf_pg"] * 0.50) + (off_base_vis * 0.50)
    xg_def_loc = (s_loc["home_ga_pg"] * 0.50) + (def_base_loc * 0.50)

    # 2. Factor real de Porteros (SV% rival vs media real de la liga)
    sv_factor_vis = (1.0 - s_vis["sv_pct"]) / max(0.05, (1.0 - media_liga_sv))
    sv_factor_loc = (1.0 - s_loc["sv_pct"]) / max(0.05, (1.0 - media_liga_sv))

    # 3. Factor real de Equipos Especiales (PP% vs PK%)
    pp_pk_loc = 1.0 + ((s_loc["pp_pct"] - (100.0 - s_vis["pk_pct"])) / 450.0)
    pp_pk_vis = 1.0 + ((s_vis["pp_pct"] - (100.0 - s_loc["pk_pct"])) / 450.0)

    # 4. Factor real de Volumen de Tiros (SF/G vs SA/G)
    tiros_factor_loc = (s_loc["sf_pg"] / max(15.0, s_vis["sa_pg"])) ** 0.25
    tiros_factor_vis = (s_vis["sf_pg"] / max(15.0, s_loc["sa_pg"])) ** 0.25

    # 5. Lambda final (Expected Goals) con ajuste natural de Playoffs (juegos más cerrados y menos penaltis)
    factor_etapa_goles = 0.92 if es_playoffs else 1.0
    lambda_loc = round(((xg_off_loc * xg_def_vis) / max(0.5, media_liga_gf)) * (sv_factor_vis ** 0.5) * pp_pk_loc * tiros_factor_loc * factor_etapa_goles, 2)
    lambda_vis = round(((xg_off_vis * xg_def_loc) / max(0.5, media_liga_gf)) * (sv_factor_loc ** 0.5) * pp_pk_vis * tiros_factor_vis * factor_etapa_goles, 2)
    total_esperado = round(lambda_loc + lambda_vis, 2)

    # 6. Probabilidad XGBoost entrenada con partidos históricos reales
    modelo_xgb = _obtener_modelo_xgb_real_nhl(dataset)
    if modelo_xgb is not None:
        vec = np.array([_construir_features_nhl(s_loc, s_vis, media_liga_gf)])
        prob_xgb_loc = float(modelo_xgb.predict_proba(vec)[0][1])
    else:
        prob_xgb_loc = 0.5

    # 7. Simulación Monte Carlo (25,000 iteraciones) con Poisson Modificado + Empty-Net
    seed_str = f"{abbr_loc}_{abbr_vis}_{l_total}_{l_pl_loc}_{l_pl_vis}_{es_playoffs}"
    seed_int = int(hashlib.md5(seed_str.encode()).hexdigest(), 16) % (10**8)
    rng = random.Random(seed_int)

    wins_loc, wins_vis = 0.0, 0.0
    covers_pl_loc, covers_pl_vis = 0.0, 0.0
    overs, unders = 0.0, 0.0

    pesos_loc = [poisson_pmf(i, lambda_loc) for i in range(14)]
    pesos_vis = [poisson_pmf(i, lambda_vis) for i in range(14)]

    for _ in range(iteraciones):
        g_loc = rng.choices(range(14), weights=pesos_loc)[0]
        g_vis = rng.choices(range(14), weights=pesos_vis)[0]

        diferencia = g_loc - g_vis
        if diferencia == 1:
            if rng.random() < 0.36:
                g_loc += 1
            elif rng.random() < 0.08:
                g_vis += 1
        elif diferencia == -1:
            if rng.random() < 0.36:
                g_vis += 1
            elif rng.random() < 0.08:
                g_loc += 1

        fin_loc, fin_vis = g_loc, g_vis

        if fin_loc == fin_vis:
            if rng.random() < prob_xgb_loc:
                ganador_loc = True
                fin_loc += 1
            else:
                ganador_loc = False
                fin_vis += 1
        else:
            ganador_loc = (fin_loc > fin_vis)

        if ganador_loc:
            wins_loc += 1.0
        else:
            wins_vis += 1.0

        if (fin_loc + l_pl_loc) > fin_vis:
            covers_pl_loc += 1.0
        if (fin_vis + l_pl_vis) > fin_loc:
            covers_pl_vis += 1.0

        tot = fin_loc + fin_vis
        if tot > l_total:
            overs += 1.0
        elif tot < l_total:
            unders += 1.0
        else:
            overs += 0.5
            unders += 0.5

    # 8. Calibración Bayesiana contra el mercado (controla falsos +EV en underdogs largos y porteros suplentes)
    sim_ml_loc = wins_loc / iteraciones
    raw_ml_loc = (sim_ml_loc * 0.70) + (prob_xgb_loc * 0.30)
    mkt_ml_loc, mkt_ml_vis = _prob_implicita_sin_vig(c_ml_loc, c_ml_vis)
    cal_ml_loc = _calibrar_contra_mercado(raw_ml_loc, mkt_ml_loc, peso_modelo=0.72)

    raw_pl_loc = covers_pl_loc / iteraciones
    raw_pl_vis = covers_pl_vis / iteraciones
    mkt_pl_loc, mkt_pl_vis = _prob_implicita_sin_vig(c_pl_loc, c_pl_vis)
    cal_pl_loc = _calibrar_contra_mercado(raw_pl_loc, mkt_pl_loc, peso_modelo=0.72)
    cal_pl_vis = _calibrar_contra_mercado(raw_pl_vis, mkt_pl_vis, peso_modelo=0.72)

    raw_over = overs / iteraciones
    raw_under = unders / iteraciones
    mkt_over, mkt_under = _prob_implicita_sin_vig(c_over, c_under)
    cal_over = _calibrar_contra_mercado(raw_over, mkt_over, peso_modelo=0.74)
    cal_under = _calibrar_contra_mercado(raw_under, mkt_under, peso_modelo=0.74)

    prob_ml_loc = round(cal_ml_loc * 100, 1)
    prob_ml_vis = round((1.0 - cal_ml_loc) * 100, 1)
    prob_pl_loc = round(cal_pl_loc * 100, 1)
    prob_pl_vis = round(cal_pl_vis * 100, 1)
    prob_over   = round(cal_over * 100, 1)
    prob_under  = round(cal_under * 100, 1)

    etapa_txt = "MODO PLAYOFFS 🏆" if es_playoffs else "Temp. Regular (L10 Adaptativo)"

    return {
        "equipo_local_abbr": abbr_loc,
        "equipo_visitante_abbr": abbr_vis,
        "proyeccion_goles": f"{lambda_loc} - {lambda_vis}",
        "total_goles_proyectado": total_esperado,
        "ml_local": {"prob": prob_ml_loc},
        "ml_visitante": {"prob": prob_ml_vis},
        "pl_local": {"linea": l_pl_loc, "prob": prob_pl_loc},
        "pl_visitante": {"linea": l_pl_vis, "prob": prob_pl_vis},
        "total_over": {"linea": l_total, "prob": prob_over},
        "total_under": {"linea": l_total, "prob": prob_under},
        "resumen_explicado": (
            f"FROST-IA [{etapa_txt}] (25k MC + Bayes Mercado): Poisson+xG + SV% Porteros ({round(s_loc['sv_pct']*100,1)}%/{round(s_vis['sv_pct']*100,1)}%) "
            f"+ PP%/PK% ({round(s_loc['pp_pct'],1)}%/{round(s_vis['pp_pct'],1)}%) + Tiros ({round(s_loc['sf_pg'],1)}/{round(s_vis['sf_pg'],1)}) "
            f"+ Elo ({s_loc.get('elo',1500)}/{s_vis.get('elo',1500)}) + XGBoost ({len(partidos_hist)} juegos). Proy: {total_esperado} goles."
        )
    }
