"""Safe Playwright control of the inspected Huawei router UI."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urldefrag

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from ireboot.config import Settings


LOGIN_PASSWORD_SELECTOR = "#login_password"
LOGIN_BUTTON_SELECTOR = "#login_btn"
RESTART_CONTROL_SELECTOR = "#icon_reboot_font"
RESTART_CONFIRMATION_TEXT = "The device will restart. Continue?"
PAGE_TIMEOUT_MS = 12_000


@dataclass(frozen=True)
class RouterResult:
    login_succeeded: bool = False
    restart_action_identified: bool = False
    restart_submitted: bool | None = False
    recovery_verified: bool = False
    failure_reason: str | None = None


class RouterSafetyError(RuntimeError):
    """The router UI did not match the known safe interaction contract."""


def is_expected_restart_confirmation(message: str, button_labels: list[str]) -> bool:
    normalized_message = " ".join(message.split())
    normalized_buttons = [" ".join(label.split()) for label in button_labels]
    return (
        normalized_message == RESTART_CONFIRMATION_TEXT
        and sorted(normalized_buttons) == ["Cancel", "Continue"]
    )


def _is_unique_visible(locator) -> bool:
    return locator.count() == 1 and locator.is_visible()


def _stop_for_human_interaction(page) -> None:
    overlays = page.locator(".el-overlay")
    if any(overlays.nth(index).is_visible() for index in range(overlays.count())):
        raise RouterSafetyError("A router dialog or overlay needs operator action.")
    body_text = page.locator("body").inner_text(timeout=2_000).casefold()
    if re.search(r"captcha|two.factor|multi.factor|verification code|mfa", body_text):
        raise RouterSafetyError("The router requires an unsupported human verification step.")


def _restart_control(page, timeout_ms: int = PAGE_TIMEOUT_MS):
    control = page.locator(RESTART_CONTROL_SELECTOR)
    try:
        control.wait_for(state="visible", timeout=timeout_ms)
    except PlaywrightError:
        _stop_for_human_interaction(page)
        raise RouterSafetyError("The inspected normal restart control did not become uniquely visible.") from None
    if control.count() != 1:
        raise RouterSafetyError("The inspected normal restart control was not unique.")
    return control


def _login_if_needed(page, settings: Settings) -> bool:
    _stop_for_human_interaction(page)
    ready = page.locator(f"{LOGIN_PASSWORD_SELECTOR}:visible, {RESTART_CONTROL_SELECTOR}:visible")
    try:
        ready.first.wait_for(state="visible", timeout=PAGE_TIMEOUT_MS)
    except PlaywrightError:
        _stop_for_human_interaction(page)
        raise RouterSafetyError("Neither the login form nor the restart control appeared.") from None
    _stop_for_human_interaction(page)
    password_field = page.locator(LOGIN_PASSWORD_SELECTOR)
    password_count = password_field.count()
    if password_count == 1 and password_field.is_visible():
        login_button = page.locator(LOGIN_BUTTON_SELECTOR)
        if not _is_unique_visible(login_button):
            raise RouterSafetyError("The inspected router login control was not unique and visible.")
        password_field.fill(settings.router_password)
        login_button.click(timeout=PAGE_TIMEOUT_MS)
        _restart_control(page)
        return True
    if password_count > 1:
        raise RouterSafetyError("The router login form did not match the inspected page.")
    _restart_control(page)
    return True


def _confirmation_continue_button(page):
    overlays = page.locator(".el-overlay")
    visible_overlays = [
        overlays.nth(index) for index in range(overlays.count())
        if overlays.nth(index).is_visible()
    ]
    if len(visible_overlays) != 1:
        raise RouterSafetyError("The restart confirmation does not match the inspected prompt.")
    dialog = visible_overlays[0]
    message = dialog.get_by_text(RESTART_CONFIRMATION_TEXT, exact=True)
    cancel = dialog.get_by_role("button", name="Cancel", exact=True)
    proceed = dialog.get_by_role("button", name="Continue", exact=True)
    if (not _is_unique_visible(message) or not _is_unique_visible(cancel)
            or not _is_unique_visible(proceed)):
        raise RouterSafetyError("The restart confirmation does not match the inspected prompt.")
    message_text = message.inner_text(timeout=2_000)
    button_labels = [cancel.inner_text(timeout=2_000), proceed.inner_text(timeout=2_000)]
    if not is_expected_restart_confirmation(message_text, button_labels):
        raise RouterSafetyError("The restart confirmation does not match the inspected prompt.")
    return proceed


def _verify_recovery(page, settings: Settings) -> tuple[bool, str | None]:
    started = time.monotonic()
    deadline = started + settings.router_recovery_timeout_seconds
    settle_until = started + min(30, settings.router_recovery_timeout_seconds / 2)
    probe_url, _ = urldefrag(settings.router_url)
    outage_observed = False
    for attempt in range(settings.router_recovery_retries):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            response = page.request.get(
                probe_url,
                headers={"Cache-Control": "no-cache"},
                max_redirects=0,
                timeout=max(1, min(2_000, int(remaining * 1_000))),
            )
            status = response.status
            response.dispose()
        except PlaywrightError as error:
            if isinstance(error, PlaywrightTimeoutError) or _is_router_unreachable(error):
                outage_observed = True
        else:
            if status in {502, 503, 504}:
                outage_observed = True
            elif 200 <= status < 400 and (outage_observed or time.monotonic() >= settle_until):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    page.goto("about:blank", wait_until="commit", timeout=PAGE_TIMEOUT_MS)
                    page.goto(settings.router_url, wait_until="domcontentloaded",
                              timeout=max(1, min(PAGE_TIMEOUT_MS, int(remaining * 1_000))))
                    if _login_if_needed(page, settings):
                        _stop_for_human_interaction(page)
                        return True, None
                except RouterSafetyError as error:
                    return False, str(error)
                except PlaywrightError:
                    pass
        remaining = deadline - time.monotonic()
        if attempt + 1 < settings.router_recovery_retries and remaining > 0:
            time.sleep(min(2.0 if attempt < 5 else 10.0, remaining))
    return False, "The router could not be reached and logged in to after restart submission."


def _is_router_unreachable(error: PlaywrightError) -> bool:
    """Only connection-level errors prove the router went offline."""
    return bool(re.search(
        r"ERR_CONNECTION_(?:REFUSED|RESET|CLOSED)|ERR_ADDRESS_UNREACHABLE|"
        r"ERR_NETWORK_UNREACHABLE|ERR_NAME_NOT_RESOLVED|ERR_INTERNET_DISCONNECTED|"
        r"ECONNREFUSED|ECONNRESET|EHOSTUNREACH|ENETUNREACH|ETIMEDOUT",
        str(error),
        re.IGNORECASE,
    ))


def run_router(settings: Settings, *, dry_run: bool) -> RouterResult:
    """Log in, optionally submit one verified restart, and verify recovery."""
    if not settings.router_password:
        return RouterResult(failure_reason="ROUTER_PASSWORD is not configured.")
    browser = None
    login_succeeded = False
    restart_identified = False
    restart_submitted: bool | None = False
    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(
                    executable_path=str(settings.chrome_path),
                    headless=settings.browser_mode == "headless",
                    chromium_sandbox=True,
                    timeout=PAGE_TIMEOUT_MS,
                )
            except PlaywrightError:
                return RouterResult(failure_reason="The configured Chromium browser could not start.")
            try:
                page = browser.new_page()
                page.set_default_timeout(PAGE_TIMEOUT_MS)
                page.set_default_navigation_timeout(PAGE_TIMEOUT_MS)
                page.goto(settings.router_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                login_succeeded = _login_if_needed(page, settings)
                _stop_for_human_interaction(page)
                restart_identified = True
                if dry_run:
                    return RouterResult(
                        login_succeeded=login_succeeded,
                        restart_action_identified=restart_identified,
                    )

                restart_control = _restart_control(page)
                restart_submitted = None
                try:
                    restart_control.click(timeout=PAGE_TIMEOUT_MS)
                except PlaywrightError:
                    recovered, _ = _verify_recovery(page, settings)
                    return RouterResult(
                        login_succeeded=True,
                        restart_action_identified=True,
                        restart_submitted=None,
                        recovery_verified=recovered,
                        failure_reason="Restart action may have been submitted; it was not retried.",
                    )
                proceed = _confirmation_continue_button(page)
                restart_submitted = False
                try:
                    proceed.click(timeout=5_000)
                except PlaywrightError:
                    restart_submitted = None
                    recovered, _ = _verify_recovery(page, settings)
                    return RouterResult(
                        login_succeeded=True,
                        restart_action_identified=True,
                        restart_submitted=None,
                        recovery_verified=recovered,
                        failure_reason="Restart submission may have occurred; it was not retried.",
                    )
                restart_submitted = True
                recovered, failure_reason = _verify_recovery(page, settings)
                return RouterResult(
                    login_succeeded=True,
                    restart_action_identified=True,
                    restart_submitted=True,
                    recovery_verified=recovered,
                    failure_reason=failure_reason,
                )
            except RouterSafetyError as error:
                return RouterResult(
                    login_succeeded=login_succeeded,
                    restart_action_identified=restart_identified,
                    restart_submitted=restart_submitted,
                    failure_reason=str(error),
                )
            except PlaywrightError:
                return RouterResult(
                    login_succeeded=login_succeeded,
                    restart_action_identified=restart_identified,
                    restart_submitted=restart_submitted,
                    failure_reason=(
                        "Restart submission may have occurred; it was not retried."
                        if restart_submitted is None
                        else "The router UI did not complete the requested step."
                    ),
                )
            finally:
                if browser is not None:
                    try:
                        browser.close()
                    except PlaywrightError:
                        pass
    except PlaywrightError:
        return RouterResult(
            login_succeeded=login_succeeded,
            restart_action_identified=restart_identified,
            restart_submitted=restart_submitted,
            failure_reason="The Chromium session did not complete cleanly.",
        )
