"""Backend configuration factories for isolated tests."""

import base64
from uuid import UUID

from finbotagents.service.backend.contracts import BackendSettings


def settings(**overrides):
    return BackendSettings(
        **(
            {
                "database_url": "postgresql://localhost/test",
                "supabase_url": "https://test-project.supabase.co",
                "supabase_publishable_key": "public-test-key",
                "supabase_service_key": "server-only-test-key",
                "encryption_keys": {"v1": base64.b64encode(b"k" * 32).decode()},
                "active_encryption_key": "v1",
                "allowed_models": {"openai": ("gpt-5.6-sol",)},
            }
            | overrides
        )
    )



OWNER = UUID("00000000-0000-4000-8000-000000000001")

def personal_settings(tmp_path, **kwargs):
    folder = tmp_path.resolve() / "chatgpt"
    folder.mkdir(mode=0o700, exist_ok=True)
    return settings(
        **(
            {
                "personal_user_id": OWNER,
                "personal_chatgpt_enabled": True,
                "personal_chatgpt_auth_file": folder / "chatgpt-auth.json",
                "allowed_models": {"chatgpt": ("gpt-5.6-sol",)},
            }
            | kwargs
        )
    )

