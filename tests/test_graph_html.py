from injex import Container


def test_graph_html_renders_self_contained_interactive_viewer() -> None:
    class Db:
        pass

    class Repo:
        def __init__(self, db: Db) -> None:
            self.db = db

    class Missing:
        pass

    class Service:
        def __init__(self, repo: Repo, missing: Missing) -> None:
            self.repo = repo
            self.missing = missing

    c = Container()
    c.add_singleton(Db, Db)
    c.add_scoped(Repo, Repo)
    c.add_transient(Service, Service)

    html = c.graph("html")
    assert html.startswith("<!DOCTYPE html>")
    assert "<svg" in html
    assert "Service" in html
    assert "Repo" in html
    assert "Db" in html
    assert "Missing" in html
    assert "singleton" in html
    assert "scoped" in html
    # Zero external CDN dependencies
    assert "<script src=" not in html
    assert "<link " not in html
