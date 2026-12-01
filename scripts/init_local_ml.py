"""
Controlled local ML benchmark and optional baseline registration script.
Preserves all 671 original memories and embeddings; never enables personalized
feedback training without genuine verified user outcomes.
"""
import argparse
import os
import sys

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SCRIPTS_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from code.src.database import SessionLocal  # noqa: E402
from code.src.evaluation import run_phase5_evaluation  # noqa: E402
from code.src.ml_pipeline import get_learning_readiness  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run local Phase 5 evaluation benchmark on chronological episodic records."
    )
    parser.add_argument(
        "--promote",
        action="store_true",
        help="Register and promote the top validation model as a synthetic episodic baseline (is_personalized=False).",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        readiness = get_learning_readiness(db)
        print("Readiness before evaluation:")
        print(f"  Episodic samples : {readiness['episodic_baseline']['total_samples']}")
        print(f"  Verified outcomes: {readiness['user_feedback_learning']['verified_outcome_records']}")
        print(f"  Feedback status  : {readiness['user_feedback_learning']['status']}")

        res = run_phase5_evaluation(db, promote_best=args.promote)
        print(f"\nEvaluation ID   : {res['evaluation_id']}")
        print(f"Dataset Version : {res['dataset_version']}")
        print(f"Best (Val) Model: {res['best_model_name']} (is_personalized={res['is_personalized']})")
        for row in res["comparison_results"]:
            v = row["validation"]
            t = row["test"]
            print(
                f"  - {row['model_name']:24s} | Val Acc={v['accuracy']:.4f} F1={v['f1_score']:.4f} "
                f"| Test Acc={t['accuracy']:.4f} F1={t['f1_score']:.4f} Brier={t['brier_score']:.4f}"
            )
        if res.get("promotion_result"):
            pr = res["promotion_result"]
            print(
                f"\nRegistry Status : {pr['version']} | promoted={pr['promoted']} | is_personalized={pr['is_personalized']}"
            )
    finally:
        db.close()


if __name__ == "__main__":
    main()
