from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, render

from .models import WrappedSnapshot


@login_required
def wrapped_view(request):
    if not settings.ENABLE_ION_WRAPPED:
        raise Http404

    if not request.user.is_student:
        return HttpResponseForbidden("Ion Wrapped is only available for students.")

    return render(request, "wrapped/coming_soon.html")


@login_required
def wrapped_debug_view(request):
    """Show the stored snapshot of the user given by ``?user=<username>``, even if Ion Wrapped is disabled.

    Superusers can see everything. 8th period administrators can only see the 8th period section, because
    everything else is about how the user browses Ion.
    """
    if not (request.user.is_superuser or request.user.is_eighth_admin):
        raise PermissionDenied

    snapshot = get_object_or_404(WrappedSnapshot.objects.for_displayed_year(), user__username=request.GET.get("user", ""))
    data = snapshot.data if request.user.is_superuser else {"eighth": snapshot.data["eighth"]}

    return JsonResponse(
        {
            "user": snapshot.user.username,
            "school_year": snapshot.school_year,
            "schema_version": snapshot.schema_version,
            "generated_at": snapshot.generated_at,
            "data": data,
        }
    )
