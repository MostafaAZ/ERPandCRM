from .models import Company


class CompanyMiddleware:
    """Set ``request.company``: the company the user is working in.

    Taken from the session (company switcher), else the user's default
    company, else the first company the user may access."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.company = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            allowed = user.allowed_companies()
            company = None
            cid = request.session.get("company_id")
            if cid:
                company = allowed.filter(pk=cid).first()
            if company is None and user.default_company_id:
                company = allowed.filter(pk=user.default_company_id).first()
            if company is None:
                company = allowed.first()
            request.company = company
        response = self.get_response(request)
        try:
            from .recent import record_view
            record_view(request, response)
        except Exception:  # remembering a page must never break it
            pass
        return response
