#!/usr/bin/env python3
"""Checks the watched addresses in prometheus.yml. No network, no Docker: python3 blackbox/test/check-targets.py [prometheus.yml]

Fails when a blank (FILL-IN) is left, a module is not in blackbox/blackbox.yml, an address is listed twice in one job, or a
server whose health is read (local-health) is not also watched for answering (local-probes): the health rule stays quiet when
a server is down. Prints how many addresses each job watches. Needs PyYAML.
"""
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def main(path):
    config = yaml.safe_load(pathlib.Path(path).read_text())
    modules = yaml.safe_load((ROOT / "blackbox/blackbox.yml").read_text())["modules"]
    jobs, problems = {}, []
    for job in config["scrape_configs"]:
        if job.get("metrics_path") != "/probe":
            continue
        name = job["job_name"]
        jobs[name] = seen = []
        for group in job["static_configs"]:
            module = group["labels"]["module"]
            if module not in modules:
                problems.append(f"{name}: module {module} is not in blackbox.yml")
            for address in group["targets"]:
                if "FILL-IN" in address:
                    problems.append(f"{name}: a blank is left: {address}")
                if address in seen:
                    problems.append(f"{name}: listed twice: {address}")
                seen.append(address)
    for address in sorted(set(jobs["local-health"]) - set(jobs["local-probes"])):
        problems.append(f"local-health: not in local-probes: {address}")
    for name, seen in jobs.items():
        print(f"{name}: {len(seen)} addresses")
    for problem in problems:
        print("FAIL", problem)
    print("STOP" if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "prometheus.yml"))
