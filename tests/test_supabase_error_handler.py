from backend.app.db.supabase import SupabaseError
from backend.app.main import app


def test_supabase_failures_are_returned_as_service_unavailable():
    assert SupabaseError in app.exception_handlers
