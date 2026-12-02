"""Every pod in k8s/base accepts connections only on the ports its Service serves.

Each Deployment and CronJob is selected by a NetworkPolicy of k8s/base that
limits incoming connections; the ports it lets in are exactly those of the
Service in front of those pods, and pods without a Service let none in.
"""

from pathlib import Path

import pytest
import yaml

BASE = Path(__file__).resolve().parent.parent / "k8s" / "base"


def _docs():
    listed = yaml.safe_load((BASE / "kustomization.yaml").read_text(encoding="utf-8"))
    for name in listed["resources"]:
        for doc in yaml.safe_load_all((BASE / name).read_text(encoding="utf-8")):
            if doc:
                yield doc


DOCS = list(_docs())


def _pod_labels():
    for doc in DOCS:
        if doc["kind"] == "Deployment":
            template = doc["spec"]["template"]
        elif doc["kind"] == "CronJob":
            template = doc["spec"]["jobTemplate"]["spec"]["template"]
        else:
            continue
        yield doc["metadata"]["name"], template["metadata"]["labels"]


PODS = list(_pod_labels())


def _selects(selector, labels):
    return all(labels.get(k) == v for k, v in (selector or {}).items())


def _service_ports(labels):
    ports = set()
    for doc in DOCS:
        if doc["kind"] == "Service" and _selects(doc["spec"]["selector"], labels):
            ports |= {p.get("targetPort", p["port"]) for p in doc["spec"]["ports"]}
    return ports


def _policies(labels):
    return [
        doc
        for doc in DOCS
        if doc["kind"] == "NetworkPolicy"
        and _selects(doc["spec"]["podSelector"].get("matchLabels"), labels)
        and "Ingress" in doc["spec"].get("policyTypes", [])
    ]


@pytest.mark.parametrize("name,labels", PODS, ids=[n for n, _ in PODS])
def test_pod_accepts_only_its_service_ports(name, labels):
    policies = _policies(labels)
    assert policies, f"{name}: no NetworkPolicy limits its incoming connections"
    allowed = set()
    for policy in policies:
        for rule in policy["spec"].get("ingress", []):
            ports = rule.get("ports")
            assert ports, f"{name}: a rule of {policy['metadata']['name']} allows every port"
            allowed |= {p["port"] for p in ports}
    assert allowed == _service_ports(labels), name


def test_every_policy_file_is_listed():
    listed = yaml.safe_load((BASE / "kustomization.yaml").read_text(encoding="utf-8"))
    for path in BASE.glob("*networkpolicy*.yaml"):
        assert path.name in listed["resources"], path.name
