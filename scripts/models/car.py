from pathlib import Path
import yaml


def load_car_navigator_link(config_path: Path) -> dict:
    """Load AnnonOS config.yml and return verified Car navigator link settings."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    modules = raw.get("modules", {})
    car_cfg = modules.get("navigator_car", {})
    disclosure = raw.get("guardrail_disclosure", {})

    local_path = Path(car_cfg.get("local_path", "Navigator/Car"))
    return {
        "enabled": bool(car_cfg.get("enabled", False)),
        "repository_url": car_cfg.get("repository_url", ""),
        "branch": car_cfg.get("branch", "main"),
        "subpath": car_cfg.get("subpath", "Car"),
        "local_path": str(local_path),
        "local_path_exists": local_path.exists(),
        "polling_sources": list(car_cfg.get("polling_sources", [])),
        "guardrail_disclosure": disclosure,
    }
