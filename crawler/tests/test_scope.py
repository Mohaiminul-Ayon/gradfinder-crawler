import pytest

from gradcrawl.classify import classify, crawl_value, is_hub, is_skipped
from gradcrawl.scope import Seeds, department_sites, normalize, on_site

SEED = {
    "id": "x-cs", "institution": "X", "department": "CS", "country": "US", "program": "PhD",
    "start_urls": ["https://CS.x.edu/grad/#top"], "scope": [{"prefix": "https://cs.x.edu/", "purpose": "department"}], "source": "test",
}


def scope(prefix, purpose="department"):
    return [{"prefix": prefix, "purpose": purpose}]


def seeds(**over):
    return Seeds([{**SEED, **over}])


def test_normalize_drops_fragment_and_host_case():
    assert normalize("HTTPS://CS.X.edu/Grad#a") == normalize("https://cs.x.edu/Grad") == "https://cs.x.edu/Grad"
    assert normalize("https://cs.x.edu") == "https://cs.x.edu/"


def test_dept_for_respects_scope_prefix():
    s = Seeds([{**SEED, "scope": scope("https://u.edu/programs/cs/", "program"), "start_urls": ["https://u.edu/programs/cs/"]}])
    assert s.dept_for("https://u.edu/programs/cs/phd") == "x-cs"
    assert s.dept_for("https://u.edu/programs/history/") is None
    assert s.dept_for("https://evil.edu/programs/cs/") is None


@pytest.mark.parametrize("over", [
    {"scope": scope("http://cs.x.edu/"), "start_urls": ["http://cs.x.edu/"]},
    {"scope": scope("https://cs.x.edu/", "anything")},
    {"scope": ["https://cs.x.edu/"]},
    {"start_urls": ["https://other.edu/"]},
    {"source": ""},
])
def test_bad_seed_rejected(over):
    with pytest.raises(ValueError):
        seeds(**over)


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError):
        Seeds([dict(SEED), dict(SEED)])


def test_classify():
    assert classify("https://x.edu/graduate/phd-admissions") == ["admissions", "phd"]
    assert classify("https://x.edu/grad/support", "Financial Aid and Funding") == ["funding"]
    assert classify("https://x.edu/people/faculty") == ["faculty"]
    assert classify("https://x.edu/about") == []


def test_skip_and_hub():
    assert is_skipped("https://x.edu/news/2026/phd-funding")
    assert is_skipped("https://x.edu/~alice/apply")
    assert is_skipped("https://x.edu/files/funding.pdf")
    assert is_skipped("https://x.edu/undergraduate/admissions")
    assert not is_skipped("https://x.edu/graduate/funding")
    assert not is_skipped("https://x.edu/prevention-research")
    assert is_hub("https://x.edu/academics/")


def test_phd_tag_needs_word_boundary():
    assert classify("https://x.edu/graduate/phd-program") == ["phd"]
    assert classify("https://x.edu/grad/x", "Ph.D. in Computer Science") == ["phd"]
    assert classify("https://x.edu/research/graphdb") == []


def test_archive_pages_skipped():
    assert is_skipped("https://x.edu/tag/faculty/")
    assert is_skipped("https://x.edu/category/faculty-in-the-media/")
    assert is_skipped("https://x.edu/faculty-in-the-media/some-story/")
    assert not is_skipped("https://x.edu/people/faculty/")


def test_admissions_tag_ignores_generic_applications():
    assert classify("https://x.edu/cca/", "Certificate in Computing Applications") == []
    assert classify("https://x.edu/graduate-studies/phd-application-requirements") == ["admissions", "grad", "phd"]
    assert classify("https://x.edu/grad/how-to-apply") == ["admissions"]


def test_facet_queries_detected():
    from gradcrawl.classify import is_facet
    assert is_facet("field_people_research_target_id=2110")
    assert is_facet("page=2") and is_facet("sort=name&x=1") and is_facet("a=1&q=phd")
    assert not is_facet("") and not is_facet("id=phd-program")


def test_department_on_a_shared_host_owns_only_its_folder():
    sites = department_sites(["https://cs.x.edu/", "https://www.y.edu/eng/cs/index.html", "https://z.edu/grad/ms-cs"])
    assert all(on_site(u, sites) for u in ("https://cs.x.edu/grad/apply", "https://y.edu/eng/cs", "https://www.y.edu/eng/cs/phd",
                                           "https://z.edu/grad/ms-cs/"))
    assert not any(on_site(u, sites) for u in ("https://www.y.edu/eng/civil/phd", "https://www.y.edu/eng/cse", "https://z.edu/grad/"))


# Admissions before degree pages, faculty lists before single professors, news last
def test_crawl_value_order():
    order = ["https://cs.x.edu/grad/admissions", "https://cs.x.edu/graduate/phd", "https://cs.x.edu/people/faculty",
             "https://cs.x.edu/about", "https://cs.x.edu/people/faculty/jane-doe", "https://cs.x.edu/news/phd-funding"]
    values = [crawl_value(u) for u in order]
    assert values == sorted(values, reverse=True) and len(set(values)) == len(values)
