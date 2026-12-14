import pytest
import requests

from fitwiki_mcp.client import WikiClient, html_state
from fitwiki_mcp.config import Config
from fitwiki_mcp.errors import WikiError

LOGIN = '<form id="dw__login" action="/doku.php"><input type="hidden" name="sectok" value="synthetic-token"><input type="hidden" name="do" value="login"></form>'
LOGGED_IN = '<script>JSINFO={"ACT":"show"}</script><a href="/obsah?do=logout">Logout</a>'


class Response:
    def __init__(self, body="", status=200, headers=None):
        self.body = body.encode()
        self.status_code = status
        self.headers = {"Content-Type": "text/html", **(headers or {})}
        self.is_redirect = status in {301, 302, 303, 307, 308}
        self.url = "https://fit-wiki.cz/obsah"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i : i + size]


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        response.url = url
        return response

    def close(self):
        pass


def client(responses):
    session = Session(responses)
    config = Config(username="synthetic-user", password="synthetic-password", request_interval=0)
    return WikiClient(config, session), session


def test_login_hidden_fields_and_single_expiration_renewal():
    c, s = client(
        [
            Response(LOGIN),
            Response(LOGGED_IN),
            Response(LOGIN),
            Response(LOGIN),
            Response(LOGGED_IN),
            Response('<div class="page">content</div>'),
        ]
    )
    assert "content" in c.get("https://fit-wiki.cz/škola/test").text
    posts = [call for call in s.calls if call[0] == "POST"]
    assert len(posts) == 2 and posts[0][2]["data"]["sectok"] == "synthetic-token"
    assert c.authenticated


def test_wrong_password_fails_without_repeated_login():
    c, s = client([Response(LOGIN), Response(LOGIN)])
    with pytest.raises(WikiError, match="AUTH_FAILED"):
        c.get("https://fit-wiki.cz/škola/test")
    assert len(s.calls) == 2


def test_denied_with_valid_session_does_not_relogin():
    c, s = client([Response('<script>JSINFO={"ACT":"denied"}</script>')])
    c.authenticated = True
    with pytest.raises(WikiError, match="ACCESS_DENIED"):
        c.get("https://fit-wiki.cz/škola/test")
    assert len(s.calls) == 1


def test_redirect_cannot_send_auth_to_external_host():
    c, s = client([Response(status=307, headers={"Location": "https://evil.test/collect"})])
    with pytest.raises(WikiError, match="INVALID_URL"):
        c._send(
            "POST",
            "https://fit-wiki.cz/doku.php",
            data={"do": "login", "u": "synthetic-user", "p": "synthetic-password"},
        )
    assert len(s.calls) == 1


def test_redirect_cannot_trigger_non_reading_action():
    c, s = client([Response(status=302, headers={"Location": "/obsah?do=logout"})])
    c.authenticated = True
    with pytest.raises(WikiError, match="INVALID_URL"):
        c.get("https://fit-wiki.cz/škola/test")
    assert len(s.calls) == 1


def test_login_html_is_never_a_download():
    c, s = client([Response(LOGIN), Response(LOGIN), Response(LOGGED_IN), Response(LOGIN)])
    c.authenticated = True
    with pytest.raises(WikiError, match="AUTH_REQUIRED"):
        c.get("https://fit-wiki.cz/_media/škola/test.pdf", attachment=True)


def test_bounded_stream_and_rate_limit():
    c, _ = client([Response("x" * 100)])
    with pytest.raises(WikiError, match="TOO_LARGE"):
        c._send("GET", "https://fit-wiki.cz/škola/test", limit=10)
    c, s = client([Response(status=429, headers={"Retry-After": "3600"})])
    with pytest.raises(WikiError, match="RATE_LIMITED"):
        c._send("GET", "https://fit-wiki.cz/škola/test")
    assert len(s.calls) == 1


def test_network_failure_is_secret_free(monkeypatch):
    monkeypatch.setattr("fitwiki_mcp.client.time.sleep", lambda _: None)
    c, _ = client([requests.ConnectionError("sensitive-internal-details")] * 3)
    with pytest.raises(WikiError) as error:
        c._send("GET", "https://fit-wiki.cz/škola/test")
    assert error.value.code == "UPSTREAM_UNAVAILABLE"
    assert "sensitive" not in str(error.value)


def test_http_200_not_found_and_denied_states():
    assert html_state('<script>JSINFO={"ACT":"notFound"}</script>') == "missing"
    assert (
        html_state(
            '<body class="paper dokuwiki mode_show tpl_bootstrap3 loggedIn notFound"><h1>Stránka neexistuje</h1></body>'
        )
        == "missing"
    )
    assert html_state('<body class="dokuwiki mode_show"><p>Error notFound</p></body>') == "ok"
    assert html_state('<div class="mode_denied"></div>') == "denied"


def test_http_200_bootstrap3_missing_page_raises_not_found():
    c, _ = client(
        [
            Response(
                '<body class="dokuwiki mode_show tpl_bootstrap3 notFound"><div class="page"><h1>Missing</h1></div></body>'
            )
        ]
    )
    c.authenticated = True
    with pytest.raises(WikiError, match="NOT_FOUND"):
        c.get("https://fit-wiki.cz/_export/xhtml/škola/předměty/bi-test/missing")
    assert c.session.headers["User-Agent"].startswith("fitwiki-mcp/")
    assert "curl" not in c.session.headers["User-Agent"]


@pytest.mark.parametrize(
    "method,url,params,data",
    [
        ("GET", "https://fit-wiki.cz/doku.php", {"do": "edit"}, None),
        ("GET", "https://fit-wiki.cz/doku.php?do=show", {"do": "logout"}, None),
        ("POST", "https://fit-wiki.cz/doku.php", None, {"do": "save", "wikitext": "not allowed"}),
        (
            "POST",
            "https://fit-wiki.cz/lib/exe/ajax.php",
            None,
            {"call": "mediaupload", "idx": "škola"},
        ),
        (
            "POST",
            "https://fit-wiki.cz/lib/exe/ajax.php",
            None,
            {"call": "index", "idx": "uživatelé"},
        ),
        (
            "POST",
            "https://fit-wiki.cz/lib/exe/ajax.php?do=edit",
            None,
            {"call": "index", "idx": "škola"},
        ),
        (
            "POST",
            "https://fit-wiki.cz/lib/exe/ajax.php",
            None,
            {"call": "index", "idx": "škola", "do": "save"},
        ),
        ("DELETE", "https://fit-wiki.cz/škola", None, None),
    ],
)
def test_request_boundary_rejects_write_actions_in_every_parameter_channel(
    method, url, params, data
):
    c, s = client([])
    with pytest.raises(WikiError):
        c._send(method, url, params=params, data=data)
    assert not s.calls


def test_namespace_index_is_read_only_post_and_recovers_expired_session():
    c, s = client(
        [
            Response(LOGIN),
            Response(LOGIN),
            Response(LOGGED_IN),
            Response('<ul class="idx"><li>Index</li></ul>'),
        ]
    )
    c.authenticated = True
    result = c.get_namespace_html("škola:státnice")
    assert "Index" in result.text
    index_calls = [call for call in s.calls if call[1].endswith("/lib/exe/ajax.php")]
    assert len(index_calls) == 2
    assert all(
        call[0] == "POST" and call[2]["data"] == {"call": "index", "idx": "škola:státnice"}
        for call in index_calls
    )


def test_transient_index_reads_retry_but_login_posts_do_not(monkeypatch):
    monkeypatch.setattr("fitwiki_mcp.client.time.sleep", lambda _: None)
    c, s = client(
        [requests.ConnectionError("transient"), Response('<ul class="idx"><li>Index</li></ul>')]
    )
    c.authenticated = True
    assert "Index" in c.get_namespace_html("škola").text
    assert len(s.calls) == 2
    c, s = client([requests.ConnectionError("transient")])
    with pytest.raises(WikiError, match="UPSTREAM_UNAVAILABLE"):
        c._send(
            "POST",
            "https://fit-wiki.cz/doku.php",
            data={"do": "login", "u": "synthetic", "p": "synthetic"},
        )
    assert len(s.calls) == 1


@pytest.mark.parametrize("call", ["lock", "mediaupload", "index"])
def test_ajax_get_cannot_write_or_silently_return_the_wrong_namespace(call):
    c, s = client([])
    with pytest.raises(WikiError, match="INVALID_URL"):
        c._send(
            "GET", "https://fit-wiki.cz/lib/exe/ajax.php", params={"call": call, "idx": "škola"}
        )
    assert not s.calls


def test_rejected_password_does_not_retry_across_calls():
    c, s = client([Response(LOGIN), Response(LOGIN)])
    for _ in range(2):
        with pytest.raises(WikiError, match="AUTH_FAILED"):
            c.get("https://fit-wiki.cz/škola/test")
    assert len(s.calls) == 2 and not c.authenticated and c.outcome == "failed"


def test_repeated_http_401_resets_authentication():
    c, s = client(
        [Response(status=401), Response(LOGIN), Response(LOGGED_IN), Response(status=401)]
    )
    c.authenticated = True
    with pytest.raises(WikiError, match="AUTH_REQUIRED"):
        c.get("https://fit-wiki.cz/škola/test")
    assert not c.authenticated and c.outcome == "required"
    assert len(s.calls) == 4


def test_unrecognized_form_or_logout_text_cannot_prove_login():
    c, s = client([Response(LOGIN.replace('name="sectok"', 'name="other"'))])
    with pytest.raises(WikiError, match="PARSE_ERROR"):
        c.login()
    assert len(s.calls) == 1
    c, s = client([Response(LOGIN), Response("<p>do=logout</p>")])
    with pytest.raises(WikiError, match="PARSE_ERROR"):
        c.login()
    assert not c.authenticated


def test_reject_unexpected_login_fields_before_credentials_leave():
    c, s = client([Response(LOGIN.replace("</form>", '<input type="hidden" name="extra"></form>'))])
    with pytest.raises(WikiError, match="INVALID_URL"):
        c.login()
    assert len(s.calls) == 1


def test_real_session_skips_intermediate_redirect_body():
    import io

    class Adapter(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            result = requests.Response()
            result.url, result.request = request.url, request
            if request.url.endswith("/first"):
                result.status_code = 302
                result.headers["Location"] = "/second"
                result.raw = io.BytesIO(b"x" * 256)
                self.redirect = result
            else:
                result.status_code = 200
                result.raw = io.BytesIO(b"ok")
            return result

        def close(self):
            pass

    session = requests.Session()
    adapter = Adapter()
    session.mount("https://", adapter)
    c = WikiClient(Config(request_interval=0), session)
    assert c._send("GET", "https://fit-wiki.cz/first", limit=8).body == b"ok"
    assert adapter.redirect.raw.closed and not adapter.redirect.content
    c.close()


@pytest.mark.parametrize("header", ["60", "Thu, 01 Jan 1970 00:01:00 GMT"])
def test_rate_limit_applies_to_following_operations(header, monkeypatch):
    from types import SimpleNamespace

    now = [0.0]
    clock = SimpleNamespace(
        monotonic=lambda: now[0], time=lambda: 0.0, sleep=lambda _: pytest.fail("unexpected sleep")
    )
    monkeypatch.setattr("fitwiki_mcp.client.time", clock)
    c, s = client([Response(status=429, headers={"Retry-After": header}), Response("ok")])
    for now[0] in [0, 59]:
        with pytest.raises(WikiError, match="RATE_LIMITED"):
            c._send("GET", "https://fit-wiki.cz/obsah")
    assert len(s.calls) == 1
    now[0] = 60
    assert c._send("GET", "https://fit-wiki.cz/obsah").text == "ok"


def test_skip_out_of_budget_interval(monkeypatch):
    c = WikiClient(Config(request_interval=100), Session([Response("ok")]))
    monkeypatch.setattr("fitwiki_mcp.client.time.sleep", lambda _: pytest.fail("unexpected sleep"))
    c._send("GET", "https://fit-wiki.cz/obsah")
    with pytest.raises(WikiError, match="UPSTREAM_UNAVAILABLE"):
        c._send("GET", "https://fit-wiki.cz/obsah")


def test_code_samples_are_not_template_state():
    assert (
        html_state(
            '<body class="mode_show"><pre>mode_denied mode_notfound id="dw__login" ACT="denied"</pre></body>'
        )
        == "ok"
    )
