from fastapi import APIRouter

from ailabox.api.v1 import (
    addresses,
    ai,
    auth,
    calendar,
    compose,
    contacts,
    domains,
    imports,
    later,
    mail,
    mailserver,
    onboarding,
    pgp,
    policies,
    push,
    search,
    senders,
    smime,
    sorting,
    suggestions,
    system,
    today,
    tokens,
    translate,
    views,
)

router = APIRouter(prefix="/api/v1")
router.include_router(system.router)
router.include_router(auth.router)
router.include_router(tokens.router)
router.include_router(mail.router)
router.include_router(onboarding.router)
router.include_router(compose.router)
router.include_router(contacts.router)
router.include_router(calendar.router)
router.include_router(search.router)
router.include_router(senders.router)
router.include_router(today.router)
router.include_router(translate.router)
router.include_router(translate.admin)
router.include_router(views.router)
router.include_router(suggestions.router)
router.include_router(sorting.router)
router.include_router(later.router)
router.include_router(addresses.router)
router.include_router(domains.router)
router.include_router(mailserver.router)
router.include_router(ai.router)
router.include_router(imports.router)
router.include_router(pgp.router)
router.include_router(policies.router)
router.include_router(smime.router)
router.include_router(push.router)
