"""Weekly: deactivate learned rules with hits >= 20 and wins / hits < 0.5 (guide 11.6).  Run: python -m scripts.retire_rules"""
from app.stages import learning


def main() -> int:
    from app.media import repair_refs

    n = learning.retire_rules()
    m = repair_refs.retire_weak()
    print(f"retired {n} rule(s) and {m} reference-bank still(s)")
    return n


if __name__ == "__main__":
    main()
