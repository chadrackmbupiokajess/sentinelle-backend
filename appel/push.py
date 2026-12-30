"""Notifications push (Web Push, clés VAPID) vers les téléphones des soignants."""

from __future__ import annotations

import json
import logging
import threading
from django.utils import timezone

from django.conf import settings

from . import push_mobile, services

logger = logging.getLogger("sentinelle")


def _cle_privee_valide() -> bool:
    cle = settings.SENTINELLE_VAPID_PRIVATE_KEY
    if not cle:
        return False
    try:
        from py_vapid import Vapid

        Vapid.from_string(cle)
        return True
    except Exception:
        logger.error("La clé privée VAPID n'est pas valide.")
        return False


def disponible() -> bool:
    return bool(
        settings.SENTINELLE_VAPID_PUBLIC_KEY and settings.SENTINELLE_VAPID_SUBJECT and _cle_privee_valide()
    )


def cle_publique() -> str | None:
    return settings.SENTINELLE_VAPID_PUBLIC_KEY if disponible() else None


def envoyer_abonnement(abonnement: dict, donnees: dict) -> tuple[bool, str]:
    """Envoie une notification à un téléphone. Renvoie (réussi, explication en cas d'échec)."""
    if not disponible():
        logger.warning("Push indisponible : clés VAPID non configurées.")
        return False, "Clés VAPID non configurées sur le serveur."
    from pywebpush import WebPushException, webpush

    try:
        appel_ou_urgence = donnees.get("type") in ("appel", "urgence", "urgence_terminee", "appel_termine")
        webpush(
            subscription_info={
                "endpoint": abonnement["endpoint"],
                "keys": {"p256dh": abonnement["p256dh"], "auth": abonnement["auth"]},
            },
            data=json.dumps(donnees, ensure_ascii=False),
            vapid_private_key=settings.SENTINELLE_VAPID_PRIVATE_KEY,
            vapid_claims={"sub": settings.SENTINELLE_VAPID_SUBJECT},
            ttl=86400 if appel_ou_urgence else 600,
            headers={"Urgency": "high" if appel_ou_urgence else "normal"},
            timeout=6,
        )
        return True, ""
    except WebPushException as exc:
        statut = exc.response.status_code if exc.response is not None else None
        detail = (exc.response.text[:200] if exc.response is not None else str(exc)).strip()
        logger.warning("Échec push vers %s (HTTP %s) : %s", _service(abonnement), statut, detail)
        if statut in (404, 410):
            services.supprimer_abonnement_push(abonnement["compte_id"], abonnement["endpoint"])
            return False, "Abonnement expiré sur ce téléphone : réactivez la cloche."
        return False, f"Refusé par {_service(abonnement)} (HTTP {statut}) : {detail}"
    except Exception as exc:  # réseau bloqué (compte gratuit PythonAnywhere…)
        logger.warning("Échec push vers %s : %s", _service(abonnement), exc)
        return False, f"Serveur de notifications injoignable ({_service(abonnement)}) : {exc}"


def _service(abonnement: dict) -> str:
    """Nom du serveur de notifications du téléphone (Google, Apple, Mozilla…), pour les messages."""
    from urllib.parse import urlparse

    return urlparse(abonnement["endpoint"]).hostname or "?"


def tester_compte(compte_id: int, vocabulaire: dict) -> dict:
    """Bouton « Tester » : notification d'essai, envoyée tout de suite, avec le résultat par téléphone."""
    abonnements = services.abonnements_push_compte(compte_id)
    resultats = []
    for abonnement in abonnements:
        reussi, detail = envoyer_abonnement(
            {**abonnement, "compte_id": compte_id},
            {
                "type": "test",
                "tag": "jessna-test",
                "titre": "🔔 Notification d'essai",
                "corps": f"Les appels arriveront ainsi, même application fermée. ({vocabulaire['personnel']} prévenu(e).)",
            },
        )
        resultats.append({"service": _service(abonnement), "ok": reussi, "erreur": detail or None})
    return {"abonnements": len(abonnements), "envoyes": sum(r["ok"] for r in resultats), "resultats": resultats}


def envoyer_compte(compte_id: int, donnees: dict) -> None:
    if disponible():
        for abonnement in services.abonnements_push_compte(compte_id):
            envoyer_abonnement({**abonnement, "compte_id": compte_id}, donnees)
    if push_mobile.disponible():
        push_mobile.envoyer_compte(compte_id, donnees)


def envoyer_etablissement(etablissement_id: int, donnees: dict, sauf_compte_id: int | None = None) -> None:
    """Tout le personnel actif de l'établissement (téléphones abonnés).
    Envoi direct par défaut : PythonAnywhere désactive les fils d'exécution des applications web
    (un fil n'y démarrerait jamais, sans aucune erreur). Sur le VPS, SENTINELLE_PUSH_ARRIERE_PLAN=1
    envoie en arrière-plan pour que la borne n'attende pas."""
    abonnements_web = services.abonnements_push_etablissement(etablissement_id) if disponible() else []
    if sauf_compte_id is not None:
        abonnements_web = [a for a in abonnements_web if a["compte_id"] != sauf_compte_id]
    abonnements_mobile = (
        services.jetons_push_mobile_etablissement(etablissement_id)
        if push_mobile.disponible()
        else []
    )
    if sauf_compte_id is not None:
        abonnements_mobile = [a for a in abonnements_mobile if a["compte_id"] != sauf_compte_id]
    if not abonnements_web and not abonnements_mobile:
        return

    def envoyer():
        for abonnement in abonnements_web:
            envoyer_abonnement(abonnement, donnees)
        for abonnement in abonnements_mobile:
            push_mobile.envoyer(abonnement, donnees)

    if not getattr(settings, "SENTINELLE_PUSH_ARRIERE_PLAN", False):
        envoyer()
        return

    def envoyer_en_arriere_plan():
        try:
            envoyer()
        finally:
            from django.db import connection

            connection.close()  # connexion ouverte par ce fil (suppression d'un abonnement expiré)

    try:
        threading.Thread(target=envoyer_en_arriere_plan, name="push-appel", daemon=True).start()
    except RuntimeError:  # fils d'exécution indisponibles : envoi direct
        envoyer()


def donnees_appel(alerte: dict, slug: str, v: dict) -> dict:
    """Appel d'un patient (ou client) : la notification reste jusqu'à la prise en charge."""
    lieu = alerte["chambre_libelle"]
    place = f" · {v['place']} {alerte['lit']}" if alerte.get("lit") else ""
    qui = f" ({alerte['patient_initiales']})" if alerte.get("patient_initiales") else ""
    return {
        "type": "appel",
        "tag": f"appel-{alerte['id']}",
        "titre": f"Appel en cours — {lieu}{place}",
        "corps": f"Appel lancé par {v['beneficiaire']}{qui}. Ouvrez JSTL pour prendre l'appel.",
        "url": f"/{slug}",
        "alerte_id": alerte["id"],
        "garder_ouverte": True,
    }


def fin_appel(alerte_id: str) -> dict:
    """Ferme la notification de l'appel sur tous les téléphones (pris en charge, terminé ou annulé)."""
    return {"type": "appel_termine", "tag": f"appel-{alerte_id}"}


def donnees_urgence(
    message_id: int,
    expediteur_nom: str,
    expediteur_role: str,
    expediteur_id: int,
    slug: str,
    v: dict,
) -> dict:
    role = v["role_infirmier"] if expediteur_role == "infirmier" else v["role_medecin"]
    return {
        "type": "urgence",
        "tag": f"urgence-privee-{message_id}",
        "titre": f"Urgence — {expediteur_nom} ({role})",
        "corps": f"Demande d'intervention envoyée par {expediteur_nom}. Ouvrez JSTL puis appuyez sur « J'arrive ».",
        "url": f"/{slug}?onglet=equipe&contact={expediteur_id}&message={message_id}",
        "message_id": message_id,
        "garder_ouverte": True,
    }


def donnees_message_prive(message: dict, slug: str) -> dict:
    vocal = message.get("type") == "audio"
    return {
        "type": "message_prive",
        "tag": f"message-prive-{message['id']}",
        "titre": f"{'Message vocal' if vocal else 'Message'} de {message['expediteur_nom']}",
        "corps": "Ouvrez Jessna pour le consulter.",
        "url": f"/{slug}?onglet=equipe&contact={message['expediteur_id']}&message={message['id']}",
        "garder_ouverte": False,
    }


def donnees_message_equipe(message: dict, slug: str, groupe_id: int | None = None) -> dict:
    suffixe_groupe = f"&groupe={groupe_id}" if groupe_id is not None else ""
    return {
        "type": "message_equipe",
        "tag": f"message-equipe-{message['id']}",
        "titre": f"💬 Transmission de {message['auteur']}",
        "corps": "Ouvrez Jessna pour consulter le message de l'équipe.",
        "url": f"/{slug}?onglet=equipe&section=transmissions&message={message['id']}{suffixe_groupe}",
        "garder_ouverte": False,
    }


def relancer_notifications_appels() -> None:
    """Rappel des appels et urgences encore actifs, réservé aux téléphones mobiles.

    Chaque rappel renvoie la notification FCM : le téléphone sonne à nouveau, comme une
    sonnerie qui continue tant que l'appel n'est pas pris en charge ou que l'urgence
    n'est pas clôturée par « J'arrive ». Appelé périodiquement par temps_reel (aucune
    tâche de fond : PythonAnywhere n'en garde pas)."""
    if not push_mobile.disponible():
        return
    from .models import Alerte, Urgence

    for a in Alerte.objects.filter(statut="en_attente").select_related(
        "chambre__etablissement", "sejour"
    ):
        etab = a.chambre.etablissement
        donnees = donnees_appel(services.alerte_dict(a), etab.slug, etab.vocabulaire)
        if (timezone.now() - a.cree_le).total_seconds() >= 60:
            donnees["type"] = "urgence"
            donnees["titre"] = f"Urgence — {donnees['titre']}"
            donnees["corps"] = "Appel toujours sans réponse. Une intervention immédiate est nécessaire."
        push_mobile.envoyer_etablissement(
            etab.id, donnees
        )
    for u in Urgence.objects.filter(actif=True).select_related(
        "message__expediteur", "destinataire__etablissement"
    ):
        etab = u.destinataire.etablissement
        push_mobile.envoyer_compte(
            u.destinataire_id,
            donnees_urgence(
                u.message_id,
                u.message.expediteur.nom,
                u.message.expediteur.role,
                u.message.expediteur_id,
                etab.slug,
                etab.vocabulaire,
            ),
        )
