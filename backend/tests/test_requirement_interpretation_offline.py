"""Staging retest regression: replay a job description through the real parse -> check -> finalise stages from several raw model answers
(the way a small model gets the logic wrong) and compare the SAVED document with what the job description's own words establish.
Offline: no model, no database."""
import json
import pytest

from services.requirements_v2.extraction import parse_response
from workers.requirements_v2_worker import checked_document, finalise_document, stable_id_factory

JD = """DevOps Engineer
Requirements:
- Experience with AWS or Azure.
- Hands-on experience with Docker and Kubernetes.
- CI/CD pipeline experience. Jenkins is required.
- Jenkins is preferred for build automation.
- Monitoring tools such as Grafana.
- Minimum 2-3 years of DevOps experience.
- Fluent in English and Arabic.
- Strong communication and teamwork skills.
"""
CATS = ["skills", "experience", "education", "certifications", "soft_skills", "domain_knowledge", "other_requirements"]


def item(text, src, imp="required", cue=None, logic=None, exp=None):
    d = {"text": text, "importance": imp, "importance_cue": cue, "source_text": src, "origin": "stated", "experience": exp}
    if logic is not None:
        d["logic"] = logic
    return d


def opts(*names):
    return {"options": [{"text": n, "acceptance": "direct", "all_of": None} for n in names], "examples": None, "ambiguity": None}


def raw_answer(skills, experience=None, soft=None):
    cats = {c: [] for c in CATS}
    cats["skills"], cats["experience"], cats["soft_skills"] = skills, experience or [], soft or []
    return {"scoreability": {"status": "scoreable", "reason": ""},
            "category_weights": {"skills": 60, "experience": 20, "education": 0, "certifications": 0, "soft_skills": 20, "domain_knowledge": 0, "other_requirements": 0},
            "categories": cats, "non_scoreable_requirements": [], "post_hiring_conditions": [], "informational_items": [], "warnings": []}


EXP = [item("Minimum 2-3 years of DevOps experience", "Minimum 2-3 years of DevOps experience.", exp={"subject": "DevOps", "min_years": 2})]
SOFT = [item("Strong communication and teamwork skills", "Strong communication and teamwork skills.")]
AWS = item("AWS or Azure", "Experience with AWS or Azure.", logic=opts("AWS", "Azure"))
CICD = item("CI/CD pipeline experience", "CI/CD pipeline experience.")
JEN_REQ = item("Jenkins", "Jenkins is required.")
JEN_PREF = item("Jenkins", "Jenkins is preferred for build automation.", imp="preferred", cue="is preferred")
LANG = [item("English", "Fluent in English and Arabic."), item("Arabic", "Fluent in English and Arabic.")]
MONITOR = item("Monitoring tools", "Monitoring tools such as Grafana.", logic={"options": None, "examples": ["Grafana"], "ambiguity": None})

VARIANTS = {
    # AND reported as two OPTIONS, Grafana kept as an example
    "and_as_options": raw_answer([AWS, item("Docker and Kubernetes", "Hands-on experience with Docker and Kubernetes.", logic=opts("Docker", "Kubernetes")),
                                  CICD, JEN_REQ, JEN_PREF, MONITOR, *LANG], EXP, SOFT),
    # the example promoted to a requirement of its own, AND as two items
    "example_as_requirement": raw_answer([AWS, item("Docker", "Hands-on experience with Docker and Kubernetes."), item("Kubernetes", "Hands-on experience with Docker and Kubernetes."),
                                          CICD, JEN_REQ, JEN_PREF, item("Grafana", "Monitoring tools such as Grafana."), *LANG], EXP, SOFT),
}


def replay(raw):
    res = parse_response(json.dumps(raw, ensure_ascii=False), JD, "stop", id_factory=stable_id_factory(JD))
    assert res.ok, res
    doc, _ = finalise_document(checked_document(res), JD)
    return doc, res


def items_of(doc, cat):
    return doc["categories"][cat]["items"]


def texts(doc, cat):
    return [i["text"] for i in items_of(doc, cat)]


def option_texts(i):
    return [o["text"] for o in ((i.get("logic") or {}).get("options") or [])]


@pytest.mark.parametrize("name", list(VARIANTS))
def test_the_saved_document_keeps_the_meaning_of_the_job_description(name):
    doc, res = replay(VARIANTS[name])
    skills = items_of(doc, "skills")
    by_text = {i["text"]: i for i in skills}

    aws = next(i for i in skills if "AWS" in i["text"])                         # AWS OR Azure: ONE scored criterion with two options
    assert option_texts(aws) == ["AWS", "Azure"]
    assert sum(1 for i in skills if "Azure" in i["text"]) == 1

    assert "Docker" in by_text and "Kubernetes" in by_text                       # Docker AND Kubernetes: two requirements, both needed
    assert not option_texts(by_text["Docker"]) and not option_texts(by_text["Kubernetes"])
    assert by_text["Docker"]["importance"] == by_text["Kubernetes"]["importance"] == "required"
    assert not any("Docker and" in i["text"] for i in skills)

    jenkins = [i for i in skills if i["text"] == "Jenkins"]                       # conflicting wording: one criterion, flagged, still required
    assert len(jenkins) == 1 and jenkins[0]["importance"] == "required"
    assert (jenkins[0]["logic"] or {}).get("ambiguity")
    assert sum(1 for i in skills if "CI/CD" in i["text"]) == 1                    # CI/CD is not scored twice

    assert not any(i["text"] == "Grafana" for i in skills)                        # Grafana is an example, not a criterion
    monitor = next(i for i in skills if i["text"].startswith("Monitoring"))
    assert monitor["logic"]["examples"] == ["Grafana"]

    assert "English" in by_text and "Arabic" in by_text                           # both languages, each with source evidence
    for lang in ("English", "Arabic"):
        assert "English and Arabic" in by_text[lang]["source_text"]

    years = items_of(doc, "experience")[0]                                        # a range is flagged for review, lower figure kept
    assert years["experience"]["min_years"] == 2
    assert "range" in years["logic"]["ambiguity"]["note"]
    assert any(i.code == "requirement_range" for i in res.review)

    assert texts(doc, "soft_skills") == ["Strong communication and teamwork skills"]   # soft skills stay out of the technical categories
    assert not any("communication" in t.lower() for t in texts(doc, "skills"))


def test_the_replay_is_deterministic():
    a, _ = replay(VARIANTS["and_as_options"])
    b, _ = replay(VARIANTS["and_as_options"])
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_options_joined_by_or_are_left_as_alternatives():
    doc, _ = replay(raw_answer([AWS, CICD, JEN_REQ, *LANG], EXP, SOFT))
    assert option_texts(items_of(doc, "skills")[0]) == ["AWS", "Azure"]
