"""Build note-system profile, consistency report, and optional AI evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.notes.ai_matcher import apply_high_confidence, evaluate
from app.notes.consistency import write_report
from app.notes.systems import apply_profile_to_notes, write_profile


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--ai", action="store_true")
    parser.add_argument("--apply-ai", action="store_true")
    parser.add_argument("--max-notes", type=int, default=20)
    args = parser.parse_args()
    profile = write_profile(args.project)
    applied = apply_profile_to_notes(args.project)
    consistency = write_report(args.project)
    output = {"profile": profile["summary"], "systems_applied": applied,
              "consistency": consistency["counts"]}
    if args.ai:
        ai = evaluate(args.project, max_notes=args.max_notes)
        output["ai"] = {"decisions": len(ai.get("decisions", [])),
                        "model": ai.get("model")}
        if args.apply_ai:
            output["ai_applied"] = apply_high_confidence(args.project)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if consistency["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
