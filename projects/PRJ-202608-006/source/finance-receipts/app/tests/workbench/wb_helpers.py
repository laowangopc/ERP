from finance_receipts.security.session import SESSION_COOKIE_NAME

def token(wb):
    return wb.app.state.session_manager.load(wb.client.cookies.get(SESSION_COOKIE_NAME)).csrf_token
