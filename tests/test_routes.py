import os
import sys
from datetime import datetime, UTC

import pytest
from bson import ObjectId

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
os.environ.setdefault("MONGO_URI", "mongodb://localhost:27017/stashsnip_test")

from app import create_app


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def sort(self, field, direction):
        reverse = direction == -1
        self.documents.sort(key=lambda document: document[field], reverse=reverse)
        return self

    def skip(self, count):
        self.documents = self.documents[count:]
        return self

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __iter__(self):
        return iter(self.documents)


class FakeSnippetsCollection:
    def __init__(self):
        self.documents = []

    def find(self, filters):
        return FakeCursor(
            [document for document in self.documents if self.matches(document, filters)]
        )

    def count_documents(self, filters):
        return len([document for document in self.documents if self.matches(document, filters)])

    def distinct(self, field):
        return sorted({document[field] for document in self.documents if document.get(field)})

    def find_one(self, filters):
        for document in self.documents:
            if self.matches(document, filters):
                return document
        return None

    def insert_one(self, document):
        document["_id"] = ObjectId()
        self.documents.append(document)

    def delete_one(self, filters):
        from types import SimpleNamespace

        for index, document in enumerate(self.documents):
            if self.matches(document, filters):
                del self.documents[index]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    def update_one(self, filters, update):
        document = self.find_one(filters)
        if document:
            document.update(update.get("$set", {}))
            for key in update.get("$unset", {}):
                document.pop(key, None)

    def matches(self, document, filters):
        for key, value in filters.items():
            if key == "$or":
                if not any(self.matches(document, clause) for clause in value):
                    return False
                continue
            if isinstance(value, dict) and "$exists" in value:
                exists = value["$exists"]
                if (key in document) != exists:
                    return False
                continue
            if isinstance(value, dict) and "$ne" in value:
                if document.get(key) == value["$ne"]:
                    return False
                continue
            if isinstance(value, dict) and "$regex" in value:
                if value["$regex"].lower() not in document.get(key, "").lower():
                    return False
                continue

            doc_val = document.get(key)
            if doc_val != value:
                if not isinstance(doc_val, list) or value not in doc_val:
                    return False
        return True


@pytest.fixture
def fake_collection(monkeypatch):
    import app.routes as routes

    collection = FakeSnippetsCollection()
    monkeypatch.setattr(routes, "snippets_collection", collection)
    return collection

@pytest.fixture
def client(fake_collection):
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        yield client


def make_test_snippet(index, language="python", tags=None):
    return {
        "_id": ObjectId(),
        "title": f"Snippet {index:02}",
        "language": language,
        "code": f"print({index})",
        "description": f"Example snippet {index}",
        "tags": tags or [],
        "deleted": False,
        "created_at": datetime(2024, 1, index, tzinfo=UTC),
        "updated_at": datetime(2024, 1, index, tzinfo=UTC),
    }


def test_home_page_loads(client):
    """Home page should return 200"""
    response = client.get("/")
    assert response.status_code == 200


def test_add_page_loads(client):
    """Add snippet page should return 200"""
    response = client.get("/add")
    assert response.status_code == 200


def test_invalid_snippet_id_returns_404(client):
    """Accessing a snippet with fake ID should return 404"""
    response = client.get("/snippet/000000000000000000000000")
    assert response.status_code == 404


def test_add_snippet_post(client):
    """Posting a valid snippet should redirect to home"""
    response = client.post(
        "/add",
        data={
            "title": "Test Snippet",
            "language": "python",
            "code": "print('hello')",
            "description": "A test snippet",
            "tags": "test, pytest",
        },
    )
    assert response.status_code == 302


def test_home_page_paginates_snippets(client, fake_collection):
    """Home page should only render one page of snippets at a time"""
    fake_collection.documents = [make_test_snippet(index) for index in range(1, 15)]

    response = client.get("/")

    assert response.status_code == 200
    assert b"14 snippets found" in response.data
    assert b"Page 1 of 2" in response.data
    assert b"Snippet 14" in response.data
    assert b"Snippet 03" in response.data
    assert b"Snippet 02" not in response.data
    assert b"Snippet 01" not in response.data


def test_pagination_preserves_filters(client, fake_collection):
    """Page links should keep search and filter query params"""
    fake_collection.documents = [
        make_test_snippet(index, language="python", tags=["flask"])
        for index in range(1, 15)
    ]
    fake_collection.documents.append(make_test_snippet(15, language="javascript", tags=["node"]))

    response = client.get("/?q=snippet&language=python&tag=flask")

    assert response.status_code == 200
    assert b"14 snippets found" in response.data
    assert b"page=2" in response.data
    assert b"q=snippet" in response.data
    assert b"language=python" in response.data
    assert b"tag=flask" in response.data
    assert b"Snippet 15" not in response.data


def test_pagination_handles_empty_results(client, fake_collection):
    """Home page should not show pagination when there are no snippets"""
    fake_collection.documents = []

    response = client.get("/")

    assert response.status_code == 200
    assert b"0 snippets found" in response.data
    assert b"Page 1 of" not in response.data


def test_search_matches_code_field(client, fake_collection):
    """Search query should match content in the code field"""
    snip1 = make_test_snippet(1)
    snip1["code"] = "def secret_function(): pass"
    snip2 = make_test_snippet(2)
    snip2["code"] = "console.log('hello')"
    fake_collection.documents = [snip1, snip2]

    response = client.get("/?q=secret_function")
    assert response.status_code == 200
    assert b"1 snippet found" in response.data
    assert b"Snippet 01" in response.data
    assert b"Snippet 02" not in response.data


def test_stats_page_loads_and_shows_data(client, fake_collection):
    """Stats page should load and render counts correctly"""
    fake_collection.documents = [
        make_test_snippet(1, language="python", tags=["flask", "api"]),
        make_test_snippet(2, language="python", tags=["flask"]),
        make_test_snippet(3, language="javascript", tags=["node"]),
    ]

    response = client.get("/stats")
    assert response.status_code == 200
    assert b"Stash Statistics" in response.data
    assert b"Total Snippets" in response.data
    assert b"3" in response.data


def test_stats_page_empty_state(client, fake_collection):
    """Stats page should render gracefully when no snippets exist"""
    fake_collection.documents = []

    response = client.get("/stats")
    assert response.status_code == 200
    assert b"Stash Statistics" in response.data
    assert b"0" in response.data

def test_delete_snippet_soft_deletes(client, fake_collection):
    """Deleting a snippet should flag it as deleted, not remove it"""
    snip = make_test_snippet(1)
    fake_collection.documents = [snip]

    response = client.post(f"/delete/{snip['_id']}")
    assert response.status_code == 302

    stored = fake_collection.find_one({"_id": snip["_id"]})
    assert stored["deleted"] is True


def test_deleted_snippet_hidden_from_index(client, fake_collection):
    """Soft-deleted snippets should not appear on the home page"""
    snip = make_test_snippet(1)
    fake_collection.documents = [snip]
    client.post(f"/delete/{snip['_id']}")

    response = client.get("/")
    assert b"Snippet 01" not in response.data


def test_restore_snippet_undoes_delete(client, fake_collection):
    """Restoring a deleted snippet should make it visible again"""
    snip = make_test_snippet(1)
    fake_collection.documents = [snip]
    client.post(f"/delete/{snip['_id']}")

    response = client.post(f"/restore/{snip['_id']}")
    assert response.status_code == 302

    stored = fake_collection.find_one({"_id": snip["_id"]})
    assert stored["deleted"] is False
    
    def test_add_snippet_duplicate_code_shows_warning(client, fake_collection):
        """Saving a snippet with code identical to an existing one should show a warning"""
        existing = make_test_snippet(1)
        existing["code"] = "print('duplicate')"
        fake_collection.documents = [existing]

        response = client.post(
            "/add",
            data={
                "title": "New Snippet",
                "language": "python",
                "code": "print('duplicate')",
                "description": "",
                "tags": "",
            },
            follow_redirects=True,
        )

        assert response.status_code == 200
        assert b"already have a snippet with identical code" in response.data


def test_add_snippet_new_code_shows_no_warning(client, fake_collection):
    """Saving genuinely new code should not trigger a duplicate warning"""
    existing = make_test_snippet(1)
    existing["code"] = "print('existing')"
    fake_collection.documents = [existing]

    response = client.post(
        "/add",
        data={
            "title": "New Snippet",
            "language": "python",
            "code": "print('brand new')",
            "description": "",
            "tags": "",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"already have a snippet with identical code" not in response.data


def test_deleted_snippet_not_viewable(client, fake_collection):
    """Viewing a soft-deleted snippet via direct URL should return 404"""
    snip = make_test_snippet(1)
    snip["deleted"] = True
    fake_collection.documents = [snip]

    response = client.get(f"/snippet/{snip['_id']}")
    assert response.status_code == 404


def test_deleted_snippet_not_editable(client, fake_collection):
    """Editing a soft-deleted snippet via direct URL should return 404"""
    snip = make_test_snippet(1)
    snip["deleted"] = True
    fake_collection.documents = [snip]

    response = client.get(f"/edit/{snip['_id']}")
    assert response.status_code == 404


def test_delete_already_deleted_snippet_returns_404(client, fake_collection):
    """Posting delete on an already-deleted snippet should return 404, not re-flash"""
    snip = make_test_snippet(1)
    snip["deleted"] = True
    fake_collection.documents = [snip]

    response = client.post(f"/delete/{snip['_id']}")
    assert response.status_code == 404


def test_non_deleted_snippet_still_viewable(client, fake_collection):
    """A snippet that is not deleted should remain viewable exactly as before"""
    snip = make_test_snippet(1)
    fake_collection.documents = [snip]

    response = client.get(f"/snippet/{snip['_id']}")
    assert response.status_code == 200
    
def test_export_markdown_downloads_file(client, fake_collection):
    """Markdown export should return a downloadable file with snippet content"""
    fake_collection.documents = [make_test_snippet(1)]

    response = client.get("/export/markdown")
    assert response.status_code == 200
    assert response.mimetype == "text/markdown"
    assert "attachment" in response.headers["Content-Disposition"]
    assert b"Snippet 01" in response.data
    assert b"```python" in response.data


def test_export_markdown_handles_empty_state(client, fake_collection):
    """Markdown export should not crash with zero snippets"""
    fake_collection.documents = []

    response = client.get("/export/markdown")
    assert response.status_code == 200
    assert b"No snippets found" in response.data

def test_trash_lists_only_deleted_snippets(client, fake_collection):
    active = make_test_snippet(1)
    deleted = make_test_snippet(2)
    deleted.update(deleted=True, deleted_at=datetime(2024, 2, 1, tzinfo=UTC))
    legacy = make_test_snippet(3)
    del legacy["deleted"]
    fake_collection.documents = [active, deleted, legacy]

    response = client.get("/trash")
    assert response.status_code == 200
    assert b"Snippet 02" in response.data
    assert b"Deleted on 2024-02-01" in response.data
    assert b"Snippet 01" not in response.data
    assert b"Snippet 03" not in response.data


def test_trash_empty_and_restore(client, fake_collection):
    snippet = make_test_snippet(1)
    snippet.update(deleted=True, deleted_at=datetime(2024, 2, 1, tzinfo=UTC))
    fake_collection.documents = [snippet]

    assert client.post(f"/restore/{snippet['_id']}").status_code == 302
    assert b"Trash is empty" in client.get("/trash").data
    assert b"Snippet 01" in client.get("/").data


def test_trash_permanent_delete_requires_confirmation(client, fake_collection):
    snippet = make_test_snippet(1)
    snippet.update(deleted=True, deleted_at=datetime(2024, 2, 1, tzinfo=UTC))
    fake_collection.documents = [snippet]
    path = f"/trash/{snippet['_id']}/delete"

    response = client.get(path)
    assert response.status_code == 200
    assert b"cannot be undone" in response.data
    assert len(fake_collection.documents) == 1
    assert client.post(path).status_code == 302
    assert fake_collection.documents == []
    assert client.post(path).status_code == 404


def test_trash_cannot_delete_active_or_unknown_snippets(client, fake_collection):
    snippet = make_test_snippet(1)
    fake_collection.documents = [snippet]
    path = f"/trash/{snippet['_id']}/delete"
    assert client.get(path).status_code == 404
    assert client.post(path).status_code == 404
    assert client.post("/trash/not-an-id/delete").status_code == 404
    assert len(fake_collection.documents) == 1
