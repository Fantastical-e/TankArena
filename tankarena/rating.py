"""OpenSkill (Weng & Lin 2011) Plackett-Luce Bayesian rating engine for FFA Battle Royale."""

import math

MU0 = 25.0
SIGMA0 = 25.0 / 3.0
BETA = SIGMA0 / 2.0
TAU = SIGMA0 / 100.0
MIN_SIGMA = 0.5

ELO_ANCHOR = 1500.0
# Exact 1v1 logistic equivalence between Weng-Lin (sqrt(2)*beta) and FIDE/LMSYS Elo (400/ln(10))
ELO_SCALE = 400.0 / (math.log(10.0) * math.sqrt(2.0) * BETA)


def tier_of(rating):
    """Map an OpenSkill Elo-scale rating to an objective competitive tier label."""
    if rating >= 1850.0:
        return "S+"
    if rating >= 1700.0:
        return "S"
    if rating >= 1550.0:
        return "A"
    if rating >= 1400.0:
        return "B"
    if rating >= 1250.0:
        return "C"
    return "D"


def mu_to_elo(mu):
    return ELO_ANCHOR + (mu - MU0) * ELO_SCALE


def sigma_to_elo(sigma):
    return sigma * ELO_SCALE


def openskill_step(mu, sigma, entries, *, beta=BETA, tau=TAU):
    """Apply one exact Weng & Lin (2011) Algorithm 4 Plackett-Luce update in-place.

    entries: sequence of (key, rank) where lower rank is better and ties share equal rank.
    """
    n = len(entries)
    if n < 2:
        return
    keys = [k for k, _ in entries]
    if len(set(keys)) < 2:
        return
    ranks = [rk for _, rk in entries]

    # Add small per-round dynamics tau once per distinct participant
    for k in set(keys):
        sigma[k] = math.hypot(sigma[k], tau)

    c = math.sqrt(sum(sigma[k] * sigma[k] + beta * beta for k in keys))
    if c <= 1e-12:
        return

    # Shift exponents by max for overflow safety
    scaled = [mu[k] / c for k in keys]
    max_s = max(scaled)
    exp_m = [math.exp(s - max_s) for s in scaled]

    sum_q = [
        sum(exp_m[j] for j in range(n) if ranks[j] >= ranks[q])
        for q in range(n)
    ]
    a_q = [
        sum(1 for j in range(n) if ranks[j] == ranks[q])
        for q in range(n)
    ]

    omega_by_key = {}
    delta_by_key = {}
    for i in range(n):
        k = keys[i]
        si = sigma[k]
        si2 = si * si
        gamma_i = si / c
        om = 0.0
        dl = 0.0
        for q in range(n):
            if ranks[q] <= ranks[i]:
                p_iq = exp_m[i] / sum_q[q]
                if q == i:
                    om += (1.0 - p_iq) / a_q[q]
                else:
                    om += (-p_iq) / a_q[q]
                dl += (gamma_i * p_iq * (1.0 - p_iq)) / a_q[q]
        omega_by_key[k] = omega_by_key.get(k, 0.0) + om * (si2 / c)
        delta_by_key[k] = delta_by_key.get(k, 0.0) + dl * (si2 / (c * c))

    for k in set(keys):
        mu[k] += omega_by_key[k]
        factor = math.sqrt(max(0.0001, 1.0 - delta_by_key[k]))
        sigma[k] = max(MIN_SIGMA, sigma[k] * factor)


def _lobby_strength_and_win_share(mu, sigma, active_keys, beta=BETA):
    """Compute native Plackett-Luce relative strength multipliers (geom mean = 1.0) and win shares (%)."""
    if not active_keys:
        return {}, {}
    c_lob = math.sqrt(sum(sigma[k] * sigma[k] + beta * beta for k in active_keys))
    if c_lob <= 1e-12:
        eq_s = {k: 1.0 for k in active_keys}
        eq_w = {k: 100.0 / len(active_keys) for k in active_keys}
        return eq_s, eq_w
    log_raw = {k: mu[k] / c_lob for k in active_keys}
    mean_lr = sum(log_raw.values()) / len(active_keys)
    strength = {k: math.exp(log_raw[k] - mean_lr) for k in active_keys}
    total_s = sum(strength.values())
    win_share = {k: 100.0 * strength[k] / total_s for k in active_keys}
    return strength, win_share


def compute_openskill_ratings(rounds_seq, all_keys, *, max_points=120):
    """Run chronological OpenSkill Plackett-Luce across FFA rounds and produce multi-view trajectories.

    rounds_seq: list of {"series_id": str, "entries": [(key, rank), ...]}
    all_keys: iterable of all competitor keys on the leaderboard.
    """
    keys = list(all_keys)
    mu = {k: MU0 for k in keys}
    sigma = {k: SIGMA0 for k in keys}
    seen = set()
    snapshots = []
    raw_breaks = []
    prev_sid = None

    for idx, rnd in enumerate(rounds_seq, 1):
        entries = rnd["entries"]
        if len(entries) < 2:
            continue
        sid = rnd.get("series_id")
        if prev_sid is not None and sid != prev_sid:
            raw_breaks.append(len(snapshots))
        prev_sid = sid

        openskill_step(mu, sigma, entries)
        for k, _ in entries:
            seen.add(k)

        active = [k for k in keys if k in seen]
        str_map, win_map = _lobby_strength_and_win_share(mu, sigma, active)
        snapshots.append((
            idx,
            {k: round(mu_to_elo(mu[k]), 1) for k in active},
            {k: round(sigma_to_elo(sigma[k]), 1) for k in active},
            {k: round(str_map[k], 2) for k in active},
            {k: round(win_map[k], 1) for k in active},
        ))

    # Downsample long histories while preserving endpoints and series break markers
    if len(snapshots) > max_points:
        step = (len(snapshots) - 1) / float(max_points - 1)
        chosen = {int(round(i * step)) for i in range(max_points)}
        chosen.add(0)
        chosen.add(len(snapshots) - 1)
        for brk in raw_breaks:
            if 0 <= brk < len(snapshots):
                chosen.add(brk)
        sampled_indices = sorted(chosen)
        idx_map = {orig: new_i for new_i, orig in enumerate(sampled_indices)}
        sampled = [snapshots[i] for i in sampled_indices]
        mapped_breaks = sorted({idx_map[b] for b in raw_breaks if b in idx_map})
    else:
        sampled = snapshots
        mapped_breaks = raw_breaks

    active_final = [k for k in keys if k in seen]
    final_str, final_win = _lobby_strength_and_win_share(mu, sigma, active_final)
    min_str = min(final_str.values()) if final_str else 1.0

    ratings = {}
    for k in keys:
        elo_val = round(mu_to_elo(mu[k]), 1)
        sig_val = round(sigma_to_elo(sigma[k]), 1)
        s_val = round(final_str[k], 2) if k in final_str else 1.0
        vs_min = round(final_str[k] / max(1e-9, min_str), 1) if k in final_str else 1.0
        w_val = round(final_win[k], 1) if k in final_win else (round(100.0 / len(keys), 1) if keys else 0.0)
        ratings[k] = {
            "elo": elo_val,
            "elo_delta": round(elo_val - ELO_ANCHOR, 1),
            "rating_sigma": sig_val,
            "mu": round(mu[k], 2),
            "sigma": round(sigma[k], 2),
            "strength": s_val,
            "strength_vs_min": vs_min,
            "pred_win_pct": w_val,
            "tier": tier_of(elo_val),
        }

    rating_series = {k: [snap[1].get(k) for snap in sampled] for k in keys}
    sigma_series = {k: [snap[2].get(k) for snap in sampled] for k in keys}
    strength_series = {k: [snap[3].get(k) for snap in sampled] for k in keys}
    win_series = {k: [snap[4].get(k) for snap in sampled] for k in keys}

    history = {
        "model": "OpenSkill Plackett-Luce",
        "labels": [f"#{snap[0]}" for snap in sampled],
        "series_breaks": mapped_breaks,
        "series": rating_series,
        "rating": rating_series,
        "sigma": sigma_series,
        "strength": strength_series,
        "win_share": win_series,
    }
    return ratings, history
