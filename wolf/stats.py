"""Small statistical primitives the diagnostic needs and the stdlib lacks.

Two functions, both pure Python: there is no scipy here and adding one for two
formulas would be a poor trade on a container this size.

The Benjamini-Hochberg procedure is ported from HKUDS/Vibe-Trading
(``agent/src/quantlib/multipletesting.py``, MIT licence), reimplemented without
numpy. The reason it is here at all is that the digest reports roughly a dozen
buckets, each with its own t-statistic, and a reader scanning them for the
convincing one is running a dozen tests while judging each at the bar for one.
Under a null where nothing has any edge, eleven buckets at p<0.05 produce about
one apparent finding per digest -- roughly seven a week, every one of them
noise. Controlling the false discovery rate cuts that by about four fifths and,
more usefully, puts an adjusted number next to the row so the correction does
not depend on the reader remembering to apply it.
"""

from __future__ import annotations

import math
import statistics
from typing import Optional, Sequence

#: Benjamini-Hochberg operates on the family of tests actually looked at, so
#: the rate is a property of the report rather than of any one bucket.
DEFAULT_FDR = 0.05


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Lentz's method)."""
    tiny = 1e-30
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta ``I_x(a, b)``."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log1p(-x)
    )
    # The continued fraction converges quickly only on one side of this point;
    # the symmetry I_x(a,b) = 1 - I_{1-x}(b,a) covers the other.
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_to_p(t: float, df: int) -> float:
    """Two-sided p-value for a t-statistic on ``df`` degrees of freedom.

    Student's t rather than a normal approximation, because the buckets this
    serves are small — a handful of trades apiece — and at df below about 30 the
    normal tail is materially thinner. Substituting it would shrink every
    p-value, which is the one direction a correction against false findings must
    never err in.

    Returns 1.0 when the statistic carries no information (no spread, no
    degrees of freedom), which is the honest reading: a bucket whose outcomes
    all landed on the same rung has not measured anything.
    """
    if df < 1 or not math.isfinite(t):
        return 1.0
    if t == 0.0:
        return 1.0
    return _betainc(df / 2.0, 0.5, df / (df + t * t))


def benjamini_hochberg(
    p_values: list[float], fdr: float = DEFAULT_FDR
) -> tuple[list[bool], list[float]]:
    """Control the false discovery rate across a family of tests.

    Bonferroni controls the chance of *any* false positive and is too strict
    here: with a dozen buckets it would demand a bar almost nothing reaches, and
    a diagnostic that can never report anything is as useless as one that
    reports everything. BH instead bounds the expected *fraction* of the
    rejections that are false, which is the quantity a reader scanning a table
    actually cares about.

    Args:
        p_values: Raw p-values, one per bucket, in the caller's order.
        fdr: Rate to control at.

    Returns:
        ``(rejected, adjusted)``, both in the caller's original order.
        ``adjusted`` is the BH-adjusted p-value, monotone in the raw one and
        clipped to 1.0, so it can be printed next to a bucket directly.
    """
    n = len(p_values)
    if n == 0:
        return [], []
    if not 0.0 < fdr < 1.0:
        raise ValueError(f"fdr must be in (0, 1), got {fdr}")

    order = sorted(range(n), key=lambda i: p_values[i])
    adjusted = [1.0] * n
    running = 1.0
    # Adjusted values are the running minimum taken from the largest rank down,
    # so they cannot decrease as the raw p-value increases.
    for rank in range(n, 0, -1):
        i = order[rank - 1]
        running = min(running, n / rank * p_values[i])
        adjusted[i] = min(1.0, running)

    # Step-up: the largest rank clearing its own threshold, and everything
    # below it, is rejected.
    cutoff = 0
    for rank in range(1, n + 1):
        if p_values[order[rank - 1]] <= rank / n * fdr:
            cutoff = rank
    rejected = [False] * n
    for rank in range(cutoff):
        rejected[order[rank]] = True
    return rejected, adjusted


def mean_gap(a: list[float], b: list[float], overlap: float = 1.0) -> Optional[dict]:
    """Welch's two-sample t for the gap between two populations of R.

    Welch rather than Student because the two sides have no reason to share a
    variance and usually do not share a size either — a layer that confirms
    twice as often as it rejects gives one bucket half the other's noise, and
    pooling them would report a precision neither side has.

    ``overlap`` is the mean number of positions held simultaneously. Trades
    running side by side in a correlated market are not independent samples, so
    a standard error computed on the nominal count overstates what was actually
    observed — by a lot. Under perfect correlation the variance of a mean over
    ``m`` simultaneous positions is ``m`` times the independent case, so the
    error is scaled by ``sqrt(overlap)`` and the degrees of freedom divided by
    it. That is the same worst case ``eff_n_floor`` reports, and it belongs
    here for the reason the floor exists: a card that prints the discount on
    one line and an undiscounted t on the next invites the reader to believe
    the wrong one, and the wrong one is always the more exciting.

    The undiscounted figures travel alongside as ``t_nominal`` — not so the
    reader can prefer them, but so the size of the discount is visible instead
    of being something to take on trust.

    Returns ``None`` when either side is too small to have a variance, which is
    the honest answer: a gap computed from one observation is a difference of
    two numbers, not a measurement.
    """
    if len(a) < 2 or len(b) < 2:
        return None
    na, nb = len(a), len(b)
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va, vb = statistics.variance(a) / na, statistics.variance(b) / nb
    se_nominal = math.sqrt(va + vb)
    if se_nominal <= 0:
        return None
    denom = va * va / (na - 1) + vb * vb / (nb - 1)
    df_nominal = ((va + vb) ** 2 / denom) if denom > 0 else 0.0

    # Below 1 there is no overlap to charge for, and a fractional divisor would
    # invent precision rather than remove it.
    m = max(1.0, overlap)
    se = se_nominal * math.sqrt(m)
    df = df_nominal / m
    return {
        "n": na + nb,
        "n_a": na,
        "n_b": nb,
        "overlap": round(m, 2),
        "eff_n": int((na + nb) / m),
        "df": max(1, int(df)),
        "gap_r": round(ma - mb, 3),
        "se_r": round(se, 3),
        "t": round((ma - mb) / se, 2),
        "se_nominal": round(se_nominal, 3),
        "t_nominal": round((ma - mb) / se_nominal, 2),
    }


# ── Deflated Sharpe Ratio (Bailey & López de Prado, 2014) ───────────────────

_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF via Acklam's rational approximation (<1e-8)."""
    if not (0.0 < p < 1.0):
        raise ValueError(f"p must be in (0, 1), got {p}")

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )

    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(
        (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    )


def expected_max_sharpe(n_trials: int, sr_std: float = 1.0) -> float:
    """Expected maximum Sharpe across ``n_trials`` independent null tests.

    Implements Bailey & López de Prado (2014) Eq. (8):
    ``sr_std * ((1 - gamma) * Z^{-1}(1 - 1/N) + gamma * Z^{-1}(1 - 1/(N*e)))``.
    """
    if n_trials <= 1 or not math.isfinite(sr_std) or sr_std <= 0.0:
        return 0.0
    z1 = _norm_ppf(1.0 - 1.0 / n_trials)
    z2 = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
    return sr_std * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)


def _invalid_dsr(
    n_obs: int,
    n_trials: int,
    *,
    sr: float = 0.0,
    skew: float = 0.0,
    kurt: float = 3.0,
    periods_per_year: float = 365.0,
) -> dict:
    return {
        "valid": False,
        "n_obs": n_obs,
        "n_trials": n_trials,
        "sr": sr,
        "sr_annual": sr * math.sqrt(periods_per_year) if math.isfinite(sr) and periods_per_year > 0 else 0.0,
        "sr0": 0.0,
        "sr0_annual": 0.0,
        "skew": skew,
        "kurt": kurt,
        "z_score": 0.0,
        "dsr": 0.0,
        "t_stat": 0.0,
        "passes_95": False,
        "passes_t3": False,
    }


def deflated_sharpe_from_stats(
    sr: float,
    n_obs: int,
    n_trials: int,
    *,
    skew: float = 0.0,
    kurt: float = 3.0,
    periods_per_year: float = 365.0,
    sr_std: Optional[float] = None,
) -> dict:
    """Compute Deflated Sharpe Ratio from per-observation summary moments.

    Args:
        sr: Per-observation (non-annualized) Sharpe ratio (``mean / stdev``).
        n_obs: Number of return observations (must be >= 3).
        n_trials: Number of strategy/filter variants tried (must be >= 1).
        skew: Sample skewness (0 for normal).
        kurt: Raw (non-excess) sample kurtosis (3 for normal).
        periods_per_year: Scaling factor for annualized Sharpe figures.
        sr_std: Optional cross-trial std of per-observation Sharpe ratios.
            Defaults to the zero-edge null ``1 / sqrt(n_obs - 1)``.
    """
    if (
        n_obs < 3
        or n_trials < 1
        or not all(math.isfinite(v) for v in (sr, skew, kurt, periods_per_year))
        or periods_per_year <= 0.0
    ):
        return _invalid_dsr(n_obs, n_trials, sr=0.0, skew=0.0, kurt=3.0, periods_per_year=max(periods_per_year, 0.0))

    sigma_sr = (1.0 / math.sqrt(n_obs - 1)) if sr_std is None else float(sr_std)
    if not math.isfinite(sigma_sr) or sigma_sr < 0.0:
        return _invalid_dsr(n_obs, n_trials, sr=sr, skew=skew, kurt=kurt, periods_per_year=periods_per_year)

    sr0 = expected_max_sharpe(n_trials, sigma_sr)
    denom_sq = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr * sr)
    if not math.isfinite(denom_sq) or denom_sq <= 1e-9:
        return _invalid_dsr(n_obs, n_trials, sr=sr, skew=skew, kurt=kurt, periods_per_year=periods_per_year)

    z = (sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(denom_sq)
    dsr = max(0.0, min(1.0, _norm_cdf(z)))
    scale = math.sqrt(periods_per_year)
    t_stat = sr * math.sqrt(n_obs)

    return {
        "valid": True,
        "n_obs": int(n_obs),
        "n_trials": int(n_trials),
        "sr": sr,
        "sr_annual": sr * scale,
        "sr0": sr0,
        "sr0_annual": sr0 * scale,
        "skew": skew,
        "kurt": kurt,
        "z_score": z,
        "dsr": dsr,
        "t_stat": t_stat,
        "passes_95": dsr >= 0.95,
        "passes_t3": t_stat >= 3.0,
    }


def deflated_sharpe(
    returns: Sequence[float],
    n_trials: int,
    *,
    periods_per_year: float = 365.0,
    sr_std: Optional[float] = None,
) -> dict:
    """Compute Deflated Sharpe Ratio directly from a return sequence."""
    vals = [float(x) for x in returns if isinstance(x, (int, float)) and math.isfinite(x)]
    n = len(vals)
    if n < 3 or n_trials < 1:
        return _invalid_dsr(n, n_trials, periods_per_year=periods_per_year)

    mean = statistics.fmean(vals)
    sd = statistics.stdev(vals)
    if not math.isfinite(sd) or sd <= 1e-12:
        return _invalid_dsr(n, n_trials, periods_per_year=periods_per_year)

    sr = mean / sd
    var_pop = sum((x - mean) ** 2 for x in vals) / n
    s_pop = math.sqrt(max(var_pop, 0.0))
    if s_pop <= 1e-12:
        skew = 0.0
        kurt = 3.0
    else:
        m3 = sum((x - mean) ** 3 for x in vals) / n
        m4 = sum((x - mean) ** 4 for x in vals) / n
        skew = m3 / (s_pop ** 3)
        kurt = m4 / (s_pop ** 4)

    return deflated_sharpe_from_stats(
        sr,
        n,
        n_trials,
        skew=skew,
        kurt=kurt,
        periods_per_year=periods_per_year,
        sr_std=sr_std,
    )
