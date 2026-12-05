import os
import secrets

SECRETS_PATH = os.getenv('SWITCHBOT_SECRETS_PATH', './secrets.json')


class Config:
    DEBUG = False
    DB_PATH = os.getenv('SWITCHBOT_DB_PATH', './db.json')
    BASE_URL = '/switchbot/api/v1'
    API_TITLE = 'switchbot_api'
    API_VERSION = '1'
    OPENAPI_VERSION = '3.0.2'
    OPENAPI_URL_PREFIX = '/doc'
    JWT_TOKEN_EXPIRE_HOURS = int(os.getenv('SWITCHBOT_JWT_TOKEN_EXPIRE_HOURS', '24'))

    @property
    def JWT_SECRET_KEY(self):
        from robutton import secret_store
        key = secret_store.get('jwt_secret_key')
        if key is None:
            key = secrets.token_urlsafe(32)
            secret_store.set('jwt_secret_key', key)
        return key

    @property
    def LOGIN_PASSWORD_HASH(self):
        from robutton import secret_store
        pw_hash = secret_store.get('login_password_hash')
        if pw_hash is None:
            raise RuntimeError(
                f"No login password set in {SECRETS_PATH}. Run: uv run robutton-login-password"
            )
        return pw_hash


class DevConfig(Config):
    DEBUG = True
