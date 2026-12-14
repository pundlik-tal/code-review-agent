# showcase

Baseline for the agentic-pattern showcase PRs. `report.py` calls `apply_discount`, so a PR that changes
its return value breaks a caller in a different file. That is what the ReAct context step looks for.
