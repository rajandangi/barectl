"""Prepare a review of one schedule from Server Settings (#640)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.models import User
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from operations import services
from operations.consent import PREPARE_PERMISSIONS
from operations.lifecycle import OperationRefused
from servers.discovery_state import server_state
from servers.models import Server

from .observation import OFF
from .panel import panel, prepared_inputs, schedule_of


@require_POST
@login_required
@permission_required(PREPARE_PERMISSIONS, raise_exception=True)
def prepare_schedule(request: HttpRequest, pk: int, group: str) -> HttpResponse:
    schedule = schedule_of(group)
    if schedule is None or not isinstance(request.user, User):
        raise Http404
    server = get_object_or_404(Server, pk=pk)
    back = redirect("server_settings", pk=pk)
    shown = panel(schedule, server_state(server), request.user)
    turning_off = request.POST.get("state") == OFF
    if not (shown.can_prepare or (turning_off and shown.can_turn_off)):
        messages.error(
            request,
            shown.gate_reason
            or shown.reading.step
            or "Check the server again before changing this schedule.",
        )
        return back
    inputs = prepared_inputs(schedule, request.POST.dict())
    if inputs is None:
        wanted = "a day, a time such as 03:30 and a time zone"
        messages.error(
            request,
            f"Choose at least one option, {wanted}." if schedule.options else f"Choose {wanted}.",
        )
        return back
    try:
        queued = services.request_prepare(server, request.user, schedule.slug, inputs=inputs)
    except OperationRefused:
        messages.error(request, "The saved connection changed. Refresh and prepare a new review.")
        return back
    except Server.DoesNotExist:
        raise Http404 from None
    if queued is None:
        messages.error(request, "Wait for the current operation before preparing this review.")
        return back
    return redirect("change_detail", operation_id=queued.pk)
