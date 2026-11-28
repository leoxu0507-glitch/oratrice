"""The bundled UI obtains active-profile limits from its own Core origin."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from oratrice_api import create_api


def test_web_chat_limits_are_served_for_the_active_profile():
    application = SimpleNamespace(configuration=SimpleNamespace(defaults={
        'chat': {'max_context_bytes': 4096, 'max_reply_tokens': 3072},
    }))
    with TestClient(create_api(application=application)) as client:
        page = client.get('/ui/')
        script = client.get('/ui/app.js')
        config = client.get('/chat/config')
    assert page.status_code == script.status_code == config.status_code == 200
    assert '/chat/config' in script.text
    assert config.json()['max_context_bytes'] == 4096
    assert config.json()['max_reply_tokens'] == 3072
