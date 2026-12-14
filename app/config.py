from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    bling_base_url: str
    bling_access_token: str

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")