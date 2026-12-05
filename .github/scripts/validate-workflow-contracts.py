from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PINNED_REF = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_action_uses(value, location):
    if value.startswith("./"):
        return
    require(PINNED_REF.fullmatch(value) is not None,
            f"{location}: uses must be pinned to a full commit SHA: {value}")


def main():
    workflows = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        try:
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        except yaml.YAMLError as error:
            raise ValueError(f"{path.relative_to(ROOT)}: invalid YAML: {error}") from error
        relative = path.relative_to(ROOT).as_posix()
        require(isinstance(data, dict), f"{relative}: expected a workflow mapping")
        require(isinstance(data.get("on"), dict), f"{relative}: missing workflow triggers")
        jobs = data.get("jobs")
        require(isinstance(jobs, dict) and jobs, f"{relative}: missing jobs")
        permissions = data.get("permissions")
        require(isinstance(permissions, dict) and permissions.get("contents") == "read",
                f"{relative}: top-level permissions must default contents to read")
        require("write-all" not in permissions.values(),
                f"{relative}: write-all permissions are not allowed")

        if path.name.endswith("-reusable.yml"):
            require("workflow_call" in data["on"],
                    f"{relative}: reusable workflow must declare on.workflow_call")

        for job_name, job in jobs.items():
            job_location = f"{relative}:jobs.{job_name}"
            require(isinstance(job, dict), f"{job_location}: expected a job mapping")
            require("runs-on" in job or "uses" in job,
                    f"{job_location}: job must declare runs-on or a reusable workflow")
            if "uses" in job:
                check_action_uses(job["uses"], f"{job_location}.uses")
            container = job.get("container")
            if isinstance(container, dict) and "image" in container:
                require("@sha256:" in container["image"],
                        f"{job_location}.container.image must be digest-pinned")
            for index, step in enumerate(job.get("steps", [])):
                require(isinstance(step, dict),
                        f"{job_location}.steps[{index}]: expected a step mapping")
                if "uses" in step:
                    check_action_uses(step["uses"], f"{job_location}.steps[{index}].uses")
        workflows[path.name] = data

    ui = workflows.get("ui-ci-reusable.yml")
    require(ui is not None, "ui-ci-reusable.yml is missing")
    registry_steps = ui["jobs"]["registry-drift"].get("steps", [])
    validate_step = next((step for step in registry_steps
                          if step.get("name") == "Validate registry (pnpm)"), None)
    require(validate_step is not None
            and validate_step.get("run") == "pnpm registry:validate"
            and validate_step.get("if") == "matrix.pm == 'pnpm'",
            "UI CI must run pnpm registry:validate in the pnpm registry-drift job")
    required = ui["jobs"].get("required", {})
    require("registry-drift" in required.get("needs", []),
            "UI registry validation must be included in the required CI aggregator")

    self_check = workflows.get("workflow-validation.yml")
    require(self_check is not None, "workflow-validation.yml is missing")
    triggers = self_check["on"]
    require(set(triggers) == {"push", "pull_request"},
            "workflow validation must not use side-effecting/manual release triggers")
    for job_name, job in self_check["jobs"].items():
        require("uses" not in job, f"workflow validation job {job_name} must not call another workflow")
        for step in job.get("steps", []):
            uses = step.get("uses", "")
            if uses:
                action_name = uses.rsplit("@", 1)[0]
                require(action_name in {"actions/checkout", "actions/setup-python"},
                        "workflow validation may use only checkout and Python setup actions")
            require("release-reusable.yml" not in uses,
                    "workflow validation must not call a release workflow")
            command = step.get("run", "")
            require(re.search(r"\b(npm|pnpm)\s+(publish|deploy)\b|\b(vercel|netlify)\s+deploy\b",
                              command, re.IGNORECASE) is None,
                    "workflow validation must not publish or deploy")

    print(f"Validated {len(workflows)} workflow YAML files, pinned action references, "
          "reusable contracts, UI registry validation, and side-effect-free CI.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"::error::{error}", file=sys.stderr)
        raise SystemExit(1)
