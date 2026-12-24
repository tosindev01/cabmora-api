import base64
import logging
from datetime import datetime
from uuid import UUID

import httpx

from app.domain.services.email_sender import EmailSender
from app.infrastructure.email.renderer import (
    render_amendment_resolved,
    render_collaboration_request,
    render_collaboration_response,
    render_consultation_booked,
    render_consultation_reminder,
    render_creator_application_received,
    render_creator_approved,
    render_creator_declined,
    render_enquiry_acknowledgement,
    render_enquiry_received,
    render_gallery_ready,
    render_invite,
    render_invoice_issued,
    render_issue_notification,
    render_password_reset,
    render_project_message,
    render_welcome_email,
)

logger = logging.getLogger(__name__)

RESEND_SEND_URL = "https://api.resend.com/emails"
TIMEOUT_SECONDS = 10.0


class ResendEmailSender(EmailSender):
    """Delivers Cabmora Flow transactional emails through the Resend REST API."""

    def __init__(
        self,
        *,
        api_key: str,
        sender_email: str,
        sender_name: str,
        support_email: str,
        admin_base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._from_header = (
            f"{sender_name} <{sender_email}>" if sender_name and "<" not in sender_email else sender_email
        )
        self._support_email = support_email
        self._admin_base_url = admin_base_url
        self._client = client

    async def _post(self, payload: dict) -> dict:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            response = await self._client.post(RESEND_SEND_URL, json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(RESEND_SEND_URL, json=payload, headers=headers)
        response.raise_for_status()
        return response.json()

    async def _deliver(
        self,
        *,
        to: str,
        message,
        category: str,
        recovery: str,
        attachment: tuple[str, bytes, str] | None = None,
        reply_to: str | None = None,
    ) -> None:
        effective_reply_to = (reply_to or "").strip() or self._support_email
        payload: dict = {
            "from": self._from_header,
            "to": [to],
            "reply_to": effective_reply_to,
            "subject": message.subject,
            "html": message.html,
            "text": message.text,
            "tags": [{"name": "category", "value": category.replace("-", "_")}],
        }
        if attachment is not None:
            filename, data, _content_type = attachment
            payload["attachments"] = [
                {
                    "filename": filename,
                    "content": base64.b64encode(data).decode(),
                }
            ]
        try:
            result = await self._post(payload)
        except httpx.HTTPStatusError as exc:
            logger.error(
                "[email:%s] Resend rejected message to %s: %s %s. %s",
                category,
                to,
                exc.response.status_code,
                exc.response.text[:400],
                recovery,
            )
        except httpx.HTTPError as exc:
            logger.error(
                "[email:%s] could not reach Resend for %s: %s. %s",
                category,
                to,
                exc,
                recovery,
            )
        else:
            logger.info("[email:%s] delivered via Resend to %s (id=%s)", category, to, result.get("id"))

    async def send_enquiry_received(
        self,
        *,
        to: str,
        name: str,
        email: str,
        phone: str | None,
        event_type: str,
        event_date: datetime | None,
        message: str,
        enquiry_id: UUID,
        reply_to: str | None = None,
        link_url: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or email or self._support_email
        message_body = render_enquiry_received(
            name=name,
            email=email,
            phone=phone,
            event_type=event_type,
            event_date=event_date,
            message=message,
            admin_url=(
                link_url
                if link_url is not None
                else (
                    f"{self._admin_base_url.rstrip('/')}/admin/enquiries/{enquiry_id}"
                    if self._admin_base_url
                    else None
                )
            ),
            support_email=contact,
        )
        await self._deliver(
            to=to,
            message=message_body,
            category="enquiry_received",
            recovery=f"Enquiry {enquiry_id} is in the console regardless.",
            reply_to=contact,
        )

    async def send_enquiry_acknowledgement(
        self, *, to: str, name: str, event_type: str, reply_to: str | None = None
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_enquiry_acknowledgement(
                name=name, event_type=event_type, support_email=contact
            ),
            category="enquiry_ack",
            recovery="",
            reply_to=contact,
        )

    async def send_consultation_reminder(
        self,
        *,
        to: str,
        recipient_first_name: str,
        with_name: str,
        starts_at: datetime,
        duration_minutes: int,
        meeting_url: str | None,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        message = render_consultation_reminder(
            first_name=recipient_first_name,
            with_name=with_name,
            starts_at=starts_at,
            duration_minutes=duration_minutes,
            meeting_url=meeting_url,
            support_email=contact,
        )
        await self._deliver(
            to=to, message=message, category="reminder", recovery="", reply_to=contact
        )

    async def send_consultation_booked(
        self,
        *,
        to: str,
        name: str,
        starts_at: datetime,
        duration_minutes: int,
        meeting_url: str | None,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        message = render_consultation_booked(
            name=name,
            starts_at=starts_at,
            duration_minutes=duration_minutes,
            meeting_url=meeting_url,
            support_email=contact,
        )
        await self._deliver(
            to=to,
            message=message,
            category="consultation_booked",
            recovery="The consultation is booked regardless — confirm by hand.",
            reply_to=contact,
        )

    async def send_password_reset(self, *, to: str, first_name: str, reset_url: str) -> None:
        message = render_password_reset(
            first_name=first_name,
            reset_url=reset_url,
            support_email=self._support_email,
        )
        await self._deliver(
            to=to,
            message=message,
            category="password_reset",
            recovery="The person can request another from the sign-in page.",
        )

    async def send_creator_application_received(
        self, *, to: str, first_name: str, studio_name: str
    ) -> None:
        await self._deliver(
            to=to,
            message=render_creator_application_received(
                first_name=first_name,
                studio_name=studio_name,
                support_email=self._support_email,
            ),
            category="creator_application_received",
            recovery=f"{studio_name} applied and was not acknowledged.",
        )

    async def send_creator_approved(
        self, *, to: str, first_name: str, studio_name: str, setup_url: str
    ) -> None:
        await self._deliver(
            to=to,
            message=render_creator_approved(
                first_name=first_name,
                studio_name=studio_name,
                setup_url=setup_url,
                support_email=self._support_email,
            ),
            category="creator_approved",
            recovery=f"{studio_name} was approved but not told. Resend from the console.",
        )

    async def send_creator_declined(
        self, *, to: str, first_name: str, studio_name: str
    ) -> None:
        await self._deliver(
            to=to,
            message=render_creator_declined(
                first_name=first_name,
                studio_name=studio_name,
                support_email=self._support_email,
            ),
            category="creator_declined",
            recovery=f"{studio_name} was declined and not told.",
        )

    async def send_gallery_ready(
        self,
        *,
        to: str,
        first_name: str,
        project_title: str,
        photo_count: int,
        gallery_url: str,
        note: str | None = None,
        hands_over_originals: bool = False,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_gallery_ready(
                first_name=first_name,
                project_title=project_title,
                photo_count=photo_count,
                gallery_url=gallery_url,
                note=note,
                hands_over_originals=hands_over_originals,
                support_email=contact,
            ),
            category="gallery_ready",
            recovery=f"Gallery link: {gallery_url}",
            reply_to=contact,
        )

    async def send_project_message(
        self,
        *,
        to: str,
        recipient_first_name: str,
        from_name: str,
        project_title: str,
        body: str,
        url: str,
        about_a_photograph: bool = False,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_project_message(
                recipient_first_name=recipient_first_name,
                from_name=from_name,
                project_title=project_title,
                body=body,
                url=url,
                about_a_photograph=about_a_photograph,
                support_email=contact,
            ),
            category="project_message",
            recovery=f"Message link: {url}",
            reply_to=contact,
        )

    async def send_amendment_resolved(
        self,
        *,
        to: str,
        first_name: str,
        project_title: str,
        request: str,
        gallery_url: str,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_amendment_resolved(
                first_name=first_name,
                project_title=project_title,
                request=request,
                gallery_url=gallery_url,
                support_email=contact,
            ),
            category="amendment_resolved",
            recovery=f"Gallery link: {gallery_url}",
            reply_to=contact,
        )

    async def send_invoice_issued(
        self,
        *,
        to: str,
        first_name: str,
        project_title: str,
        number: str,
        amount: str,
        due_at: datetime,
        invoice_url: str,
        document: tuple[str, bytes, str] | None = None,
        bank=None,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_invoice_issued(
                first_name=first_name,
                project_title=project_title,
                number=number,
                amount=amount,
                due_at=due_at,
                invoice_url=invoice_url,
                bank=bank,
                support_email=contact,
            ),
            category="invoice_issued",
            recovery=f"Invoice {number} was not delivered to {to}.",
            attachment=document,
            reply_to=contact,
        )

    async def send_invite(
        self, *, to: str, first_name: str, invite_url: str, reply_to: str | None = None
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        message = render_invite(
            first_name=first_name,
            invite_url=invite_url,
            support_email=contact,
        )
        await self._deliver(
            to=to,
            message=message,
            category="invite",
            recovery=f"Invite link (send manually if needed): {invite_url}",
            reply_to=contact,
        )

    async def send_welcome_email(
        self,
        *,
        to: str,
        first_name: str,
        is_creator: bool,
        studio_name: str | None = None,
        plan_name: str | None = None,
        dashboard_url: str,
    ) -> None:
        await self._deliver(
            to=to,
            message=render_welcome_email(
                first_name=first_name,
                is_creator=is_creator,
                studio_name=studio_name,
                plan_name=plan_name,
                dashboard_url=dashboard_url,
                support_email=self._support_email,
            ),
            category="welcome_account",
            recovery="",
        )

    async def send_collaboration_request(
        self,
        *,
        to: str,
        recipient_first_name: str,
        requester_name: str,
        requester_role: str,
        project_title: str,
        proposed_role: str,
        proposed_date: str,
        budget_or_split: str,
        message: str,
        community_url: str,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_collaboration_request(
                recipient_first_name=recipient_first_name,
                requester_name=requester_name,
                requester_role=requester_role,
                project_title=project_title,
                proposed_role=proposed_role,
                proposed_date=proposed_date,
                budget_or_split=budget_or_split,
                message=message,
                community_url=community_url,
                support_email=contact,
            ),
            category="collaboration_request",
            recovery=f"Community link: {community_url}",
            reply_to=contact,
        )

    async def send_collaboration_response(
        self,
        *,
        to: str,
        recipient_first_name: str,
        creator_name: str,
        project_title: str,
        proposed_role: str,
        status: str,
        community_url: str,
        reply_to: str | None = None,
    ) -> None:
        contact = (reply_to or "").strip() or self._support_email
        await self._deliver(
            to=to,
            message=render_collaboration_response(
                recipient_first_name=recipient_first_name,
                creator_name=creator_name,
                project_title=project_title,
                proposed_role=proposed_role,
                status=status,
                community_url=community_url,
                support_email=contact,
            ),
            category="collaboration_response",
            recovery=f"Community link: {community_url}",
            reply_to=contact,
        )

    async def send_issue_notification(
        self,
        *,
        to: str,
        recipient_first_name: str,
        reference_number: str,
        category: str,
        summary: str,
        status_label: str,
        resolution: str | None = None,
        portal_url: str | None = None,
        is_admin_alert: bool = False,
        is_status_update: bool = False,
        reporter_name: str = "",
        reporter_email: str = "",
        detail: str | None = None,
    ) -> None:
        await self._deliver(
            to=to,
            message=render_issue_notification(
                recipient_first_name=recipient_first_name,
                reference_number=reference_number,
                category=category,
                summary=summary,
                status_label=status_label,
                resolution=resolution,
                portal_url=portal_url,
                support_email=self._support_email,
                is_admin_alert=is_admin_alert,
                is_status_update=is_status_update,
                reporter_name=reporter_name,
                reporter_email=reporter_email,
                detail=detail,
            ),
            category="issue_notification",
            recovery=f"Issue {reference_number} is saved in the database.",
        )
