"""Role-based access for screens."""
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect


def role_required(*roles):
    """Allow signed-in users holding any of ``roles`` (role codes). No roles
    means any signed-in user."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                return redirect(f"/login/?next={request.path}")
            if request.company is None:
                raise PermissionDenied("Your account is not linked to any company.")
            if roles and not user.has_role(*roles):
                raise PermissionDenied("Your role does not have access to this screen.")
            return view(request, *args, **kwargs)

        wrapper.allowed_roles = roles
        return wrapper

    return decorator


def can(user, *roles):
    return user.is_authenticated and user.has_role(*roles)
