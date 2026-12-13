"""Browser-bound local conversations. Never expose the provider or service token to the page."""
import hashlib
import hmac
import os
from pathlib import Path
import secrets

COOKIE = 'baoxian_review_browser'


class BrowserChat:
    def __init__(self, secret):
        self.secret = secret.encode()

    def _sign(self, nonce):
        return hmac.digest(self.secret, b'browser-v1:'+nonce.encode(), 'sha256').hex()

    def _owner(self, request):
        nonce, _, proof = request.cookies.get(COOKIE,'').partition('.')
        if len(nonce) == 48 and proof.isascii() and hmac.compare_digest(self._sign(nonce), proof):
            return hashlib.sha256(nonce.encode()).hexdigest()
        return None

    def ensure_browser(self, request, response):
        if not self._owner(request):
            nonce = secrets.token_hex(24)
            response.set_cookie(COOKIE, nonce+'.'+self._sign(nonce), httponly=True,
                                samesite='strict', max_age=30*86400)

    def identify(self, request):
        from baoxian_api.identity import TenantPrincipal
        owner = self._owner(request)
        if not owner:
            return False
        request.state.principal = TenantPrincipal(tenant_id='local', principal_id=owner, client_id='web')
        return True


def bind_chat(app, directory, version):
    key = os.environ.pop('REVIEW_GATEWAY_KEY', '')
    if not key:
        return None
    from baoxian_api.agent_runtime.gateway_client import GatewayClient
    from baoxian_api.insurance_gateway import GatewayConversationService
    from baoxian_api.insurance_conversation import conversation_router

    gateway = GatewayClient(os.environ['REVIEW_GATEWAY_URL'],key,timeout=240)
    sessions = GatewayConversationService(Path(os.environ['REVIEW_CHAT_DIR'])/version,
                                          gateway, tenant_id='local',runtime_id=version,
                                          published_edition=version)

    class Products:
        @staticmethod
        def available(pid):
            return pid in directory

        @staticmethod
        def get(pid):
            if pid not in directory:
                raise ValueError('本版没有该产品')
            return directory[pid]

    app.include_router(conversation_router(None, Products(), None, None,
                                           tenant_conversations=sessions.for_principal))
    return BrowserChat(key)
