"""FCM delivery to native Android app installations."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from pathlib import Path

from django.conf import settings

from . import services

logger = logging.getLogger("sentinelle")

_lock = threading.Lock()
_APP_NAME = "sentinelle-mobile-fcm"


def disponible() -> bool:
    chemin = getattr(settings, "SENTINELLE_FCM_CREDENTIALS", "")
    return bool(chemin and Path(chemin).is_file())


def _firebase_app():
    import firebase_admin
    from firebase_admin import credentials

    try:
        return firebase_admin.get_app(_APP_NAME)
    except ValueError:
        with _lock:
            try:
                return firebase_admin.get_app(_APP_NAME)
            except ValueError:
                chemin = getattr(settings, "SENTINELLE_FCM_CREDENTIALS", "")
                if not chemin or not Path(chemin).is_file():
                    raise RuntimeError("Le fichier de compte de service Firebase est absent.")
                return firebase_admin.initialize_app(
                    credentials.Certificate(chemin),
                    name=_APP_NAME,
                )


def _notification(donnees: dict) -> tuple[str, str] | None:
    type_notification = donnees.get("type")
    if type_notification == "appel":
        return "Nouvel appel", "Une personne demande de l’aide. Ouvrez Jessna pour les détails."
    if type_notification == "urgence":
        return "Urgence Jessna", "Un membre de l’équipe demande votre aide."
    if type_notification == "message_prive":
        return "Nouveau message privé", "Ouvrez Jessna pour consulter votre message."
    if type_notification == "message_equipe":
        return "Nouvelle transmission", "Un message a été envoyé à l’équipe."
    if type_notification == "test":
        return "Notification d’essai", "Les notifications Jessna sont activées sur cet appareil."
    return None


def _son_notification(type_notification: str) -> tuple[str, str]:
    if type_notification == "appel":
        return "jessna-appels-v2", "jessna_appel"
    if type_notification == "urgence":
        return "jessna-urgences-v2", "jessna_urgent"
    return "jessna-messages-v2", "jessna_message"


def envoyer(abonnement: dict, donnees: dict) -> tuple[bool, str]:
    notification = _notification(donnees)
    if not notification:
        return False, "Ce type d’événement ne produit pas de notification mobile."
    if not disponible():
        return False, "Le compte de service Firebase n’est pas configuré."

    from firebase_admin import messaging

    type_notification = donnees.get("type")
    urgent = type_notification in ("appel", "urgence")
    channel_id, son = _son_notification(type_notification)
    payload = {
        cle: str(donnees[cle])
        for cle in ("type", "url", "tag", "alerte_id", "message_id")
        if cle in donnees
    }
    try:
        message = messaging.Message(
            token=abonnement["jeton"],
            notification=messaging.Notification(title=notification[0], body=notification[1]),
            data=payload,
            android=messaging.AndroidConfig(
                priority="high" if urgent else "normal",
                ttl=timedelta(hours=24 if urgent else 1),
                notification=messaging.AndroidNotification(
                    channel_id=channel_id,
                    sound=son,
                    priority="high" if urgent else "default",
                    tag=str(donnees.get("tag", "")) or None,
                ),
            ),
        )
        messaging.send(message, app=_firebase_app())
        return True, ""
    except messaging.UnregisteredError:
        services.supprimer_jeton_push_mobile(abonnement["compte_id"], abonnement["jeton"])
        logger.info("Jeton FCM expiré supprimé pour le compte %s.", abonnement["compte_id"])
        return False, "Jeton FCM expiré."
    except Exception as exc:
        logger.warning("Échec FCM vers le compte %s : %s", abonnement.get("compte_id"), exc)
        return False, f"Échec d’envoi FCM : {exc}"


def envoyer_compte(compte_id: int, donnees: dict) -> None:
    for abonnement in services.jetons_push_mobile_compte(compte_id):
        envoyer(abonnement, donnees)


def envoyer_etablissement(etablissement_id: int, donnees: dict, sauf_compte_id: int | None = None) -> None:
    abonnements = services.jetons_push_mobile_etablissement(etablissement_id)
    if sauf_compte_id is not None:
        abonnements = [a for a in abonnements if a["compte_id"] != sauf_compte_id]
    for abonnement in abonnements:
        envoyer(abonnement, donnees)
