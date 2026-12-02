import numpy as np


def top_factors(clf, X, values, n=5):
    return top_factors_with_method(clf, X, values, n)[0]


def _positive_class_values(shap_values):
    if isinstance(shap_values, list):
        if len(shap_values) < 2:
            raise ValueError("Classifier SHAP output is missing the positive class.")
        shap_values = shap_values[1]
    values = np.asarray(shap_values)
    if values.ndim == 3:
        if values.shape[2] < 2:
            raise ValueError("Classifier SHAP output has no positive-class values.")
        values = values[:, :, 1]
    if values.ndim != 2 or values.shape[0] != 1:
        raise ValueError("Classifier SHAP output does not match the flight row.")
    return values[0]


def _positive_class_base(explainer):
    expected = np.asarray(explainer.expected_value)
    if expected.ndim == 0:
        return float(expected)
    if expected.size < 2:
        raise ValueError("Classifier SHAP base value is invalid.")
    return float(expected.reshape(-1)[1])


def _raw_positive_score(clf, X):
    score = np.asarray(clf.predict(X, raw_score=True), dtype=float)
    if score.ndim == 0:
        return float(score)
    if score.ndim == 1:
        return float(score[0])
    if score.shape[1] < 2:
        raise ValueError("Classifier raw score has no positive-class output.")
    return float(score[0, 1])


def _verify_additivity(contributions, base_value, raw_score):
    if not np.all(np.isfinite(contributions)) or not np.isfinite(base_value):
        raise ValueError("Explanation contains non-finite contributions.")
    if not np.isclose(
        float(np.sum(contributions)) + base_value,
        raw_score,
        rtol=1e-4,
        atol=1e-4,
    ):
        raise ValueError("Classifier explanations failed the raw-score additivity check.")


def top_factors_with_method(clf, X, values, n=5):
    try:
        import shap

        explainer = shap.TreeExplainer(clf, model_output="raw")
        shap_values = explainer.shap_values(X)
        impact_values = _positive_class_values(shap_values)
        _verify_additivity(
            impact_values,
            _positive_class_base(explainer),
            _raw_positive_score(clf, X),
        )
        method = "shap"
    except Exception:
        contributions = np.asarray(
            clf.booster_.predict(X, pred_contrib=True)[0],
            dtype=float,
        )
        if contributions.size != len(X.columns) + 1:
            raise ValueError("LightGBM contributions do not match model features.")
        impact_values = contributions[:-1]
        _verify_additivity(
            impact_values,
            float(contributions[-1]),
            _raw_positive_score(clf, X),
        )
        method = "lightgbm_pred_contrib"

    if len(impact_values) != len(X.columns):
        raise ValueError("Explanation feature order does not match the model input.")
    names = list(X.columns)
    labels = {
        "airline": "Airline",
        "origin": "Origin airport",
        "dest": "Destination airport",
        "month": "Month",
        "day_of_week": "Day of week",
        "dep_hour": "Scheduled departure hour",
        "is_holiday": "Holiday",
        "distance": "Distance",
        "sched_duration": "Scheduled duration",
        "origin_dep_count": "Departures scheduled at origin",
        "airline_delay_rate": "Airline historical delay rate",
        "origin_delay_rate": "Origin historical delay rate",
        "dest_delay_rate": "Destination historical delay rate",
        "route_delay_rate": "Route historical delay rate",
    }
    out = []
    for index in np.argsort(-np.abs(impact_values))[:n]:
        name = names[index]
        factor = labels.get(name)
        if factor is None and name.startswith("o_"):
            factor = "Origin " + name[2:].replace("_", " ")
        if factor is None and name.startswith("d_"):
            factor = "Destination " + name[2:].replace("_", " ")
        out.append({
            "factor": factor or name,
            "value": values.get(name),
            "effect": "increases delay risk" if impact_values[index] > 0 else "reduces delay risk",
            "direction": "increases" if impact_values[index] > 0 else "reduces",
            "impact": round(float(impact_values[index]), 3),
            "contribution_magnitude": round(float(abs(impact_values[index])), 3),
        })
    return out, method
