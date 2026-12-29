class Adapter:
    def __init__(self, client):
        self.client = client
        self.language = None
        self.writes = []
        self.revisions = {}

    def open_language(self, language, user):
        assert language == "en"
        self.language = language

    def close_language(self):
        self.language = None

    def assert_identity(self, user):
        assert user == "ChatGPT"

    def user_rights(self):
        return {"edit"}

    def available_change_tags(self):
        return {"chatgpt"}

    def read_page(self, title):
        row = self.client.data[self.language][title]
        return True, row["revision_id"], row["text"]

    def read_pages(self, titles):
        return {title: self.read_page(title) for title in titles}

    def read_revision(self, title, revision):
        return self.revisions.get((title, revision))

    def write_page(self, **kwargs):
        self.writes.append(kwargs)
        title = kwargs["title"]
        exists, revision, _ = self.read_page(title)
        assert exists and kwargs["create_only"] is False
        assert kwargs["base_revision_id"] == revision
        new = revision + 1
        self.client.add("en", title, kwargs["text"], new)
        self.revisions[(title, new)] = {
            "parent_id": revision, "text": kwargs["text"], "user": kwargs["expected_user"],
            "summary": kwargs["summary"], "tags": kwargs["tags"],
        }
        return new
