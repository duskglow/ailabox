"""Checking an outgoing relay's settings by signing in to it. Nothing is sent."""

from __future__ import annotations

import asyncio
import smtplib
import socket
import ssl

TIMEOUT = 15.0


class RelayCheckError(Exception):
    """A readable reason the relay couldn't be used."""


def _check(host: str, port: int, implicit_tls: bool, username: str, password: str) -> None:
    context = ssl.create_default_context()
    smtp: smtplib.SMTP
    try:
        if implicit_tls:
            smtp = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(host, port, timeout=TIMEOUT)
    except socket.gaierror as e:
        raise RelayCheckError(f"Can't find {host}. Check the server name.") from e
    except ssl.SSLError as e:
        raise RelayCheckError(
            f"The secure connection to {host} failed ({e.reason or e}). If the provider says "
            "to use STARTTLS on this port, untick “Encrypted from the start”."
        ) from e
    except (TimeoutError, ConnectionError, OSError) as e:
        raise RelayCheckError(
            f"Couldn't connect to {host} on port {port} ({e.__class__.__name__}). Check the "
            "port; some networks block outgoing mail ports."
        ) from e
    try:
        smtp.ehlo()
        if not implicit_tls:
            if not smtp.has_extn("starttls"):
                raise RelayCheckError(
                    f"{host} doesn't offer an encrypted connection on port {port}, so your "
                    "password would be sent unprotected. Use the provider's TLS port."
                )
            smtp.starttls(context=context)
            smtp.ehlo()
        if username:
            try:
                smtp.login(username, password)
            except smtplib.SMTPAuthenticationError as e:
                raise RelayCheckError(
                    "The relay didn't accept the user name or password. Many providers use "
                    "separate SMTP credentials, not your account login."
                ) from e
            except smtplib.SMTPNotSupportedError as e:
                raise RelayCheckError(f"{host} doesn't accept a sign-in on this port.") from e
    except ssl.SSLError as e:
        raise RelayCheckError(f"The secure connection to {host} failed ({e.reason or e}).") from e
    except (smtplib.SMTPException, OSError) as e:
        raise RelayCheckError(f"{host} answered unexpectedly: {e}") from e
    finally:
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):
            smtp.close()


async def check_relay(
    host: str, port: int, implicit_tls: bool, username: str, password: str
) -> None:
    """Connect, encrypt and sign in, then hang up. Raises RelayCheckError with a reason."""
    await asyncio.to_thread(_check, host, port, implicit_tls, username, password)
