"""NSF grants matched to our professors, offline."""

from datetime import date, datetime, timezone

from gradcrawl import nsf
from gradcrawl.publish import build
from test_csrankings import FILES, make_db  # X University (x.edu) with Ada K. Lovelace; University of Y (y.org)
from gradcrawl import csrankings

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)


def award(i, first, last, email, awardee="X University", title="CAREER: Robust parsing", exp="08/31/2029", dir="CISE"):
    return {"id": str(i), "title": title, "piFirstName": first, "piLastName": last, "piEmail": email,
            "awardeeName": awardee, "expDate": exp, "dirAbbr": dir}


def test_pages_and_splits_busy_date_ranges():
    calls = []

    def get(params):
        calls.append(params)
        busy = params["expDateStart"] == "01/01/2027" and params["expDateEnd"] == "12/31/2027"
        total = 3500 if busy else 150
        return {"metadata": {"totalCount": total}, "award": [{"id": f"{params['expDateStart']}-{params['offset']}"}]}

    got = nsf.awards(date(2027, 1, 1), date(2027, 12, 31), get)
    assert len(got) == 4  # two halves, two pages each
    assert {c["offset"] for c in calls} == {0, 100} and all(c["cfdaNumber"] == "47.070" for c in calls)


def test_grants_go_to_our_professors_only(tmp_path):
    conn = make_db(tmp_path)
    csrankings.run(conn, FILES, NOW)  # adds Wei Wang at X and Grace Hopper at Y
    grants = [
        award(1, "Ada", "Lovelace", "ada@cs.x.edu", exp="08/31/2028"),
        award(2, "Ada", "Lovelace", "ADA@cs.x.edu", title="Collaborative Research: Speech", exp="08/31/2030"),
        award(3, "Grace", "Hopper", "grace@gmail.com", awardee="University of Y"),  # no university address: the award's
        award(4, "Wei", "Wang", "wei@x.edu"), award(5, "Wei", "Wang", "wei.wang@x.edu"),  # two addresses: no email
        award(6, "Alan", "Turing", "alan@x.edu"),                          # not one of our professors
        award(7, "Ada", "Lovelace", "ada@x.edu", title="Travel: ACL 2027"),  # not research money
        award(8, "Ada", "Lovelace", "ada@x.edu", dir="MPS"),
    ]
    assert nsf.run(conn, grants, NOW) == {"awards": 8, "professors": 3, "with_email": 2}
    assert nsf.fresh(conn, NOW)
    profs = {p["name"]: p for p in build(conn, NOW)["professors"]}
    ada = profs["Ada K. Lovelace"]["nsf"]
    assert ada["email"] == "ada@cs.x.edu" and [g["id"] for g in ada["grants"]] == ["2", "1"]  # latest end first
    assert ada["grants"][0] == {"id": "2", "title": "Collaborative Research: Speech", "ends": "2030-08-31",
                                "url": "https://www.nsf.gov/awardsearch/showAward?AWD_ID=2"}
    assert profs["Grace Hopper"]["nsf"]["email"] == "grace@gmail.com"
    assert profs["Wei Wang"]["nsf"]["email"] is None and len(profs["Wei Wang"]["nsf"]["grants"]) == 2
    assert "nsf" not in profs.get("Alan Turing", {})
    assert build(conn, NOW)["coverage"]["professors_with_nsf_grants"] == 3
