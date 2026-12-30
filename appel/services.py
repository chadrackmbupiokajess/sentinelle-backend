"""
Logique métier de Sentinelle (portée depuis l'ancien backend FastAPI, base.py).

Toutes les fonctions travaillent DANS un établissement : un soignant ne voit et ne
modifie que les données du sien. Les dictionnaires renvoyés ont exactement la forme
attendue par le frontend.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils.text import slugify

from .models import (
    AbonnementPush,
    Alerte,
    AppareilPatient,
    Chambre,
    Compte,
    EcouteVocalEquipe,
    Etablissement,
    GroupeTransmission,
    JetonPushMobile,
    LogoEtablissement,
    Message,
    MessagePrive,
    RolePersonnalise,
    Sejour,
    ServiceEtablissement,
    SessionSoignant,
    TypeEtablissement,
    Urgence,
)
from .vocabulaire import maj
from .outils import (
    ErreurMetier,
    empreinte_jeton,
    iso,
    maintenant,
    mot_de_passe_temporaire,
    mot_de_passe_valide,
    nouveau_code,
    nouveau_jeton,
)

DUREE_ACTIVATION = timedelta(days=7)
# Adresses réservées aux pages de l'application (localhost:3000/<adresse>).
ADRESSES_RESERVEES = {
    "admin", "plateforme", "infirmier", "c", "chambre", "api", "gestion", "static", "ws",
    "_next", "e", "aide", "connexion", "inscription", "compte", "robots-txt", "favicon-ico",
    "robotstxt", "faviconico", "icones", "horsligne",
}

STATUTS_ACTIFS = Alerte.STATUTS_ACTIFS
RE_IDENTIFIANT = re.compile(r"^[a-z0-9][a-z0-9._-]{2,29}$")
LITS_MAX = 40
ECHECS_AVANT_BLOCAGE = 5
DUREE_BLOCAGE = timedelta(minutes=5)
ESSAIS_CODE_SALLE_MAX = 25  # codes de séjour faux tolérés par salle avant blocage
SORTIE_PREVUE_MAX = timedelta(days=365)
EXPIRATION_PERMANENTE = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

def duree_sejour() -> timedelta:
    return timedelta(days=settings.SENTINELLE_SEJOUR_JOURS)


def expiration_session(t: datetime, permanente: bool = False) -> datetime:
    if permanente:
        return EXPIRATION_PERMANENTE
    jours = settings.SENTINELLE_SESSION_JOURS
    return t + timedelta(days=jours) if jours > 0 else EXPIRATION_PERMANENTE


# ==========================================================================
# Représentations JSON (identiques à l'ancienne API)
# ==========================================================================
def compte_public(c: Compte) -> dict:
    return {
        "id": c.id,
        "identifiant": c.identifiant,
        "nom": c.nom,
        "role": c.role,
        "role_personnalise": (
                {"code": c.role_personnalise.code, "nom": c.role_personnalise.nom, "niveau_acces": c.role_personnalise.niveau_acces}
            if c.role_personnalise_id else None
        ),
        "statut": c.statut,
        "cree_le": iso(c.cree_le),
        "doit_changer": bool(c.doit_changer),
        "etablissement": etablissement_public(c.etablissement) if c.etablissement_id else None,
    }


def etablissement_public(e: Etablissement) -> dict:
    """Ce que voient les écrans : nom, adresse, type, vocabulaire et logo."""
    base = f"/api/etablissements/{e.slug}"
    return {
        "id": e.id,
        "nom": e.nom,
        "slug": e.slug,
        "type": e.type.nom,
        "vocabulaire": e.vocabulaire,
        "actif": e.actif,
        # Adresses relatives au backend ; « ?v= » change à chaque nouveau logo.
        "logo": f"{base}/logo?v={e.logo_version}" if e.a_logo else None,
        "icone": f"{base}/icone?v={e.logo_version}" if e.a_logo else None,
    }


def chambre_dict(ch: Chambre, avec_code: bool = False, complete: bool = False) -> dict:
    d = {"id": ch.numero, "libelle": ch.libelle, "service": ch.service, "lits": ch.lits}
    if avec_code or complete:
        d["code"] = ch.code
    if complete:
        d["essais_sejour"] = ch.essais_sejour
    return d


def sejour_public(s: Sejour | None) -> dict | None:
    if s is None:
        return None
    return {
        "id": s.id,
        "chambre_id": s.chambre.numero,
        "lit": s.lit,
        "code": s.code,
        "initiales": s.initiales,
        "admis_le": iso(s.admis_le),
        "admis_par": s.admis_par,
        "expire_le": iso(s.expire_le),
        "sortie_prevue": iso(s.sortie_prevue),
    }


def alerte_dict(a: Alerte | None) -> dict | None:
    if a is None:
        return None
    return {
        "id": a.id,
        "chambre_id": a.chambre.numero,
        "statut": a.statut,
        "cree_le": iso(a.cree_le),
        "accuse_le": iso(a.accuse_le),
        "accuse_par": a.accuse_par,
        "termine_le": iso(a.termine_le),
        "termine_par": a.termine_par,
        "annule_le": iso(a.annule_le),
        "lit": a.lit,
        "sejour_id": a.sejour_id,
        "chambre_libelle": a.chambre.libelle,
        "chambre_service": a.chambre.service,
        "patient_initiales": a.sejour.initiales if a.sejour_id and a.sejour else "",
    }


def message_dict(m: Message, compte_id: int | None = None) -> dict:
    audio_disponible = bool(m.audio)
    deja_ecoute = (
        m.type == "audio"
        and EcouteVocalEquipe.objects.filter(message_id=m.id, ecoute_le__isnull=False).exists()
    )
    return {"id": m.id, "auteur": m.auteur, "auteur_id": m.auteur_compte_id, "groupe_id": m.groupe_id, "texte": m.texte,
            "cree_le": iso(m.cree_le), "type": m.type, "audio_type": m.audio_type,
            "audio_disponible": audio_disponible, "vocal_expire_le": iso(m.vocal_expire_le),
            "suppression_pour_tous_possible": bool(
                compte_id is not None and m.auteur_compte_id == compte_id
                and m.cree_le >= maintenant() - timedelta(hours=13)
                and (m.type != "audio" or (audio_disponible and not deja_ecoute))
            )}


def message_prive_dict(m: MessagePrive, compte_id: int | None = None) -> dict:
    return {
        "id": m.id,
        "expediteur_id": m.expediteur_id,
        "expediteur_nom": m.expediteur.nom,
        "destinataire_id": m.destinataire_id,
        "texte": m.texte,
        "cree_le": iso(m.cree_le),
        "lu_le": iso(m.lu_le),
        "type": m.type,
        "audio_type": m.audio_type,
        "audio_disponible": bool(m.audio),
        "suppression_pour_tous_possible": bool(
            compte_id is not None and m.expediteur_id == compte_id
            and m.cree_le >= maintenant() - timedelta(hours=13)
            and (m.type != "audio" or bool(m.audio))
        ),
    }


def _alertes():
    return Alerte.objects.select_related("chambre", "sejour")


def _messages_prives():
    return MessagePrive.objects.select_related("expediteur").defer("audio")


# ==========================================================================
# Établissements
# ==========================================================================
def _code_chambre_libre(numero: str) -> str:
    """Code de porte : le lien « numéro-code » doit désigner une seule chambre, tous établissements confondus."""
    while True:
        code = nouveau_code(4)
        if not Chambre.objects.filter(numero=numero, code=code).exists():
            return code


def _adresse_libre(nom: str, sauf_id: int | None = None) -> str:
    """Adresse collée, sans tiret : « Jessna Hôpital » → « jessnahopital » (puis jessnahopital2…)."""
    base = slugify(nom).replace("-", "")[:50] or "etablissement"
    adresse, n = base, 2
    while adresse in ADRESSES_RESERVEES or Etablissement.objects.filter(slug=adresse).exclude(id=sauf_id).exists():
        adresse, n = f"{base}{n}", n + 1
    return adresse


def _code_activation_libre() -> str:
    while True:
        code = f"{nouveau_code(4)}-{nouveau_code(4)}"
        if not Etablissement.objects.filter(code_activation=code).exists():
            return code


def _code_acces_libre() -> str:
    while True:
        code = nouveau_code(8)
        if not Etablissement.objects.filter(code_acces=code).exists():
            return code


def _afficher_code_acces(code: str) -> str:
    return f"{code[:4]}-{code[4:]}" if len(code) == 8 else code


def code_acces_etablissement(etab: Etablissement, renouveler: bool = False) -> str:
    if renouveler or not etab.code_acces:
        etab.code_acces = _code_acces_libre()
        etab.save(update_fields=["code_acces"])
    return _afficher_code_acces(etab.code_acces)


def etablissement_par_code_acces(code: str) -> Etablissement:
    code_normalise = re.sub(r"[-\s]", "", (code or "")).upper()
    etab = (
        Etablissement.objects.select_related("type")
        .filter(code_acces=code_normalise, actif=True)
        .first()
        if len(code_normalise) == 8
        else None
    )
    if not etab:
        raise ErreurMetier("Code d’établissement invalide.", 404)
    return etab


def _type(type_id: int | None) -> TypeEtablissement:
    t = TypeEtablissement.objects.filter(id=type_id).first() if type_id else None
    t = t or TypeEtablissement.objects.filter(nom="Hôpital").first() or TypeEtablissement.objects.first()
    if not t:
        raise ErreurMetier("Créez d'abord un type d'établissement.", 400)
    return t


def creer_etablissement(nom: str, type_id: int | None = None) -> Etablissement:
    """Nouvel établissement (par le propriétaire) : adresse et code d'activation (7 jours). Vide au départ."""
    nom = " ".join(nom.split())
    if len(nom) < 2:
        raise ErreurMetier("Indiquez le nom de l'établissement.")
    t = maintenant()
    etab = Etablissement.objects.create(
        nom=nom[:80],
        type=_type(type_id),
        slug=_adresse_libre(nom),
        code_acces=_code_acces_libre(),
        code_activation=_code_activation_libre(),
        code_activation_expire=t + DUREE_ACTIVATION,
    )
    # Aucun lieu au départ : l'établissement crée lui-même ses chambres, tables… et leurs places.
    return etab


def nouveau_code_activation(etab: Etablissement) -> Etablissement:
    if etab.active_le:
        raise ErreurMetier("Cet établissement est déjà activé.", 409)
    etab.code_activation = _code_activation_libre()
    etab.code_activation_expire = maintenant() + DUREE_ACTIVATION
    etab.save(update_fields=["code_activation", "code_activation_expire"])
    return etab


def etablissement_par_activation(code: str) -> Etablissement:
    """Code d'activation valable (existe, pas utilisé, pas expiré), sinon « Code invalide »."""
    code = (code or "").strip().upper().replace(" ", "")
    if len(code) == 8 and "-" not in code:
        code = f"{code[:4]}-{code[4:]}"
    etab = Etablissement.objects.select_related("type").filter(code_activation=code, actif=True).first() if code else None
    if not etab or etab.active_le or not etab.code_activation_expire or etab.code_activation_expire < maintenant():
        raise ErreurMetier("Code invalide.", 404)
    return etab


def etablissement_par_adresse(slug: str) -> Etablissement:
    etab = Etablissement.objects.select_related("type").filter(slug=(slug or "").strip().lower()).first()
    if not etab or not etab.actif:
        raise ErreurMetier("Établissement introuvable.", 404)
    return etab


# ----------------------------------------------------------------- logo
TAILLE_MAX_LOGO = 1024 * 1024  # 1 Mo par image (le navigateur les réduit à 512 px avant l'envoi)
SIGNATURES_IMAGES = {
    "image/png": lambda b: b.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
}


def _verifier_image(donnees: bytes, types: tuple[str, ...], quoi: str) -> str:
    """Type réel de l'image (d'après son contenu, pas son nom). SVG refusé : il peut contenir du code."""
    if not donnees:
        raise ErreurMetier(f"{quoi} : image vide.")
    if len(donnees) > TAILLE_MAX_LOGO:
        raise ErreurMetier(f"{quoi} : image trop lourde (1 Mo au maximum).", 413)
    for t in types:
        if SIGNATURES_IMAGES[t](donnees):
            return t
    raise ErreurMetier(f"{quoi} : format non pris en charge (PNG, JPEG ou WebP).", 415)


def changer_logo(etab: Etablissement, image: bytes, icone: bytes, icone_masquable: bytes) -> dict:
    type_image = _verifier_image(image, ("image/png", "image/jpeg", "image/webp"), "Logo")
    _verifier_image(icone, ("image/png",), "Icône")
    _verifier_image(icone_masquable, ("image/png",), "Icône")
    with transaction.atomic():
        LogoEtablissement.objects.update_or_create(
            etablissement=etab,
            defaults={"image": image, "type": type_image, "icone": icone, "icone_masquable": icone_masquable, "modifie_le": maintenant()},
        )
        etab.a_logo, etab.logo_version = True, etab.logo_version + 1
        etab.save(update_fields=["a_logo", "logo_version"])
    return etablissement_public(etab)


def retirer_logo(etab: Etablissement) -> dict:
    with transaction.atomic():
        LogoEtablissement.objects.filter(etablissement=etab).delete()
        etab.a_logo, etab.logo_version = False, etab.logo_version + 1  # jamais deux fois la même adresse
        etab.save(update_fields=["a_logo", "logo_version"])
    return etablissement_public(etab)


def image_logo(adresse: str, quelle: str) -> tuple[bytes, str] | None:
    """quelle : « logo », « icone » ou « icone-masquable ». None si l'établissement n'a pas de logo."""
    etab = etablissement_par_adresse(adresse)
    logo = LogoEtablissement.objects.filter(etablissement=etab).first() if etab.a_logo else None
    if not logo:
        return None
    if quelle == "logo":
        return bytes(logo.image), logo.type
    return bytes(logo.icone if quelle == "icone" else logo.icone_masquable), "image/png"


def renommer_etablissement(etab: Etablissement, nom: str) -> dict:
    nom = " ".join(nom.split())
    if len(nom) < 2:
        raise ErreurMetier("Indiquez le nom de l'établissement.")
    etab.nom = nom[:80]
    etab.save(update_fields=["nom"])  # l'adresse ne change pas (déjà imprimée, partagée…)
    return etablissement_public(etab)


# ==========================================================================
# Comptes
# ==========================================================================
def premier_compte() -> bool:
    """Vrai tant qu'aucun établissement n'existe."""
    return not Etablissement.objects.exists()


def contacts_medicaux(etab: Etablissement) -> list[dict]:
    comptes = Compte.objects.filter(
        etablissement=etab, statut="actif", role__in=("infirmier", "medecin", "admin")
    ).select_related("role_personnalise")
    return [
        {
            "id": c.id,
            "nom": c.nom,
            # Keep the permission role stable, and expose the custom display label separately.
            "role": "medecin" if c.role in ("medecin", "admin") else "infirmier",
            "role_personnalise": (
                {"code": c.role_personnalise.code, "nom": c.role_personnalise.nom, "niveau_acces": c.role_personnalise.niveau_acces}
                if c.role_personnalise_id else None
            ),
        }
        for c in sorted(comptes, key=lambda c: c.nom.lower())
    ]


def _verifier_nouveau_compte(
    identifiant: str, nom: str, mot_de_passe: str, etab: Etablissement | None = None
) -> tuple[str, str]:
    """Format des champs ; si etab est donné, l'identifiant doit être libre DANS cet établissement."""
    identifiant = identifiant.strip().lower()
    nom = " ".join(nom.split())
    if not RE_IDENTIFIANT.match(identifiant):
        raise ErreurMetier(
            "Identifiant : 3 à 30 caractères, lettres minuscules, chiffres, point, tiret ou souligné."
        )
    if len(nom) < 2:
        raise ErreurMetier("Indiquez votre nom complet.")
    erreur = mot_de_passe_valide(mot_de_passe)
    if erreur:
        raise ErreurMetier(erreur)
    if etab is not None and Compte.objects.filter(etablissement=etab, identifiant=identifiant).exists():
        raise ErreurMetier("Cet identifiant est déjà utilisé dans cet établissement.", 409)
    return identifiant, nom


def inscrire(identifiant: str, nom: str, mot_de_passe: str, adresse: str) -> Compte:
    """Demande de compte du personnel, sur l'adresse de l'établissement : validée par un administrateur."""
    etab = etablissement_par_adresse(adresse)
    if not etab.active_le:
        raise ErreurMetier("Cet établissement n'est pas encore activé par son administrateur.", 409)
    identifiant, nom = _verifier_nouveau_compte(identifiant, nom, mot_de_passe, etab)
    try:
        with transaction.atomic():
            return Compte.objects.create_user(
                identifiant, mot_de_passe, etablissement=etab, nom=nom[:60], role="infirmier", statut="en_attente"
            )
    except IntegrityError:
        raise ErreurMetier("Cet identifiant est déjà utilisé dans cet établissement.", 409)


def activer_etablissement(code: str, identifiant: str, nom: str, mot_de_passe: str) -> Compte:
    """Le responsable utilise le code d'activation : son compte devient l'administrateur. Code consommé."""
    identifiant, nom = _verifier_nouveau_compte(identifiant, nom, mot_de_passe)
    with transaction.atomic():
        etab = etablissement_par_activation(code)
        # Usage unique, même si deux personnes valident en même temps.
        if not Etablissement.objects.filter(id=etab.id, active_le__isnull=True, code_activation=etab.code_activation).update(
            active_le=maintenant(), code_activation=None, code_activation_expire=None
        ):
            raise ErreurMetier("Code invalide.", 404)
        compte = Compte.objects.create_user(  # établissement neuf : aucun compte, identifiant forcément libre
            identifiant, mot_de_passe, etablissement=etab, nom=nom[:60], role="admin", statut="actif",
            valide_par="Code d'activation",
        )
    return Compte.objects.select_related("etablissement", "etablissement__type").get(id=compte.id)


def authentifier(identifiant: str, mot_de_passe: str, adresse: str | None = None) -> Compte:
    """Connexion. Sur la page d'un établissement (adresse), seuls ses comptes sont acceptés."""
    identifiant = identifiant.strip().lower()
    candidats = Compte.objects.select_related("etablissement", "etablissement__type").filter(identifiant=identifiant)
    if adresse:
        # Page d'un établissement : seulement ses comptes (un même identifiant peut exister ailleurs).
        candidats = candidats.filter(etablissement__slug=adresse.strip().lower())
    elif len(candidats) > 1:
        candidats = candidats.filter(etablissement__isnull=False)
        if len(candidats) > 1:
            raise ErreurMetier(
                "Connectez-vous depuis l'adresse de votre établissement (ex. …/mon-etablissement).", 409
            )
    compte = candidats.first()
    if compte and compte.bloque_jusqua and compte.bloque_jusqua > maintenant():
        raise ErreurMetier("Trop d'essais. Réessayez dans quelques minutes.", 429)
    if not compte or not compte.check_password(mot_de_passe):
        if not compte:
            Compte().set_password(mot_de_passe)  # même durée que l'identifiant existe ou non
        else:
            echecs = compte.echecs + 1
            if echecs >= ECHECS_AVANT_BLOCAGE:
                Compte.objects.filter(id=compte.id).update(
                    echecs=0, bloque_jusqua=maintenant() + DUREE_BLOCAGE
                )
            else:
                Compte.objects.filter(id=compte.id).update(echecs=echecs)
        raise ErreurMetier("Identifiant ou mot de passe incorrect.", 401)
    if compte.statut == "en_attente":
        raise ErreurMetier("Votre compte attend la validation d'un administrateur.", 403)
    if compte.statut != "actif":
        raise ErreurMetier("Ce compte est désactivé. Contactez un administrateur.", 403)
    if compte.etablissement_id is None:
        raise ErreurMetier("Ce compte sert à la gestion de la plateforme : connectez-vous sur la page /plateforme.", 403)
    if not compte.etablissement.actif:
        raise ErreurMetier("Cet établissement est suspendu. Contactez le support.", 403)
    Compte.objects.filter(id=compte.id).update(echecs=0, bloque_jusqua=None)
    return compte


# ----------------------------------------------------------------- sessions
def creer_session(compte: Compte, appareil: str = "", permanente: bool = False) -> str:
    jeton = nouveau_jeton()
    t = maintenant()
    SessionSoignant.objects.create(
        empreinte=empreinte_jeton(jeton),
        compte=compte,
        cree_le=t,
        vu_le=t,
        expire_le=expiration_session(t, permanente=permanente),
        appareil=appareil[:120],
    )
    SessionSoignant.objects.filter(expire_le__lt=t).delete()  # ménage
    return jeton


def compte_par_jeton(jeton: str | None) -> Compte | None:
    """Compte actif (d'un établissement actif) lié au jeton, ou None."""
    if not jeton:
        return None
    t = maintenant()
    session = (
        SessionSoignant.objects.select_related("compte", "compte__etablissement", "compte__etablissement__type")
        .filter(empreinte=empreinte_jeton(jeton))
        .first()
    )
    if not session or session.expire_le < t:
        return None
    compte = session.compte
    if compte.statut != "actif" or not compte.etablissement_id or not compte.etablissement.actif:
        return None
    expiration = expiration_session(t, permanente=True)
    if session.expire_le != expiration or t - session.vu_le > timedelta(hours=1):
        SessionSoignant.objects.filter(empreinte=session.empreinte).update(
            vu_le=t, expire_le=expiration
        )
    return compte


def supprimer_session(jeton: str) -> None:
    SessionSoignant.objects.filter(empreinte=empreinte_jeton(jeton)).delete()


def supprimer_sessions_compte(compte_id: int) -> None:
    SessionSoignant.objects.filter(compte_id=compte_id).delete()


def changer_mot_de_passe(compte: Compte, actuel: str, nouveau: str) -> None:
    compte = Compte.objects.get(id=compte.id)
    if not compte.check_password(actuel):
        raise ErreurMetier("Mot de passe actuel incorrect.", 401)
    erreur = mot_de_passe_valide(nouveau)
    if erreur:
        raise ErreurMetier(erreur)
    if actuel == nouveau:
        raise ErreurMetier("Choisissez un mot de passe différent de l'actuel.")
    compte.set_password(nouveau)
    compte.doit_changer = False
    compte.save(update_fields=["password", "doit_changer"])


# ------------------------------------------------------------ notifications
def enregistrer_abonnement_push(compte: Compte, endpoint: str, p256dh: str, auth: str) -> None:
    AbonnementPush.objects.update_or_create(
        endpoint=endpoint,
        defaults={"compte": compte, "p256dh": p256dh, "auth": auth, "cree_le": maintenant()},
    )


def abonnements_push_compte(compte_id: int) -> list[dict]:
    return list(AbonnementPush.objects.filter(compte_id=compte_id).values("endpoint", "p256dh", "auth"))


def abonnements_push_etablissement(etablissement_id: int) -> list[dict]:
    """Téléphones abonnés du personnel actif de l'établissement."""
    return list(
        AbonnementPush.objects.filter(compte__etablissement_id=etablissement_id, compte__statut="actif").values(
            "endpoint", "p256dh", "auth", "compte_id"
        )
    )


def supprimer_abonnement_push(compte_id: int, endpoint: str) -> None:
    AbonnementPush.objects.filter(compte_id=compte_id, endpoint=endpoint).delete()


def enregistrer_jeton_push_mobile(compte: Compte, jeton: str, plateforme: str) -> None:
    empreinte = hashlib.sha256(jeton.encode("utf-8")).hexdigest()
    JetonPushMobile.objects.update_or_create(
        empreinte=empreinte,
        defaults={"jeton": jeton, "compte": compte, "plateforme": plateforme, "cree_le": maintenant()},
    )


def jetons_push_mobile_compte(compte_id: int) -> list[dict]:
    return list(
        JetonPushMobile.objects.filter(compte_id=compte_id).values("empreinte", "jeton", "plateforme", "compte_id")
    )


def jetons_push_mobile_etablissement(etablissement_id: int) -> list[dict]:
    return list(
        JetonPushMobile.objects.filter(
            compte__etablissement_id=etablissement_id,
            compte__statut="actif",
        ).values("empreinte", "jeton", "plateforme", "compte_id")
    )


def supprimer_jeton_push_mobile(compte_id: int, jeton: str) -> None:
    empreinte = hashlib.sha256(jeton.encode("utf-8")).hexdigest()
    JetonPushMobile.objects.filter(compte_id=compte_id, empreinte=empreinte).delete()


# ------------------------------------------------------------ administration
def lister_comptes(etab: Etablissement) -> list[dict]:
    t = maintenant()
    comptes = (
        Compte.objects.select_related("etablissement", "etablissement__type", "role_personnalise")
        .filter(etablissement=etab)
        .annotate(nb_sessions=Count("sessions", filter=Q(sessions__expire_le__gt=t)))
    )
    rang = {"en_attente": 0, "actif": 1}
    comptes = sorted(comptes, key=lambda c: (rang.get(c.statut, 2), c.nom.lower()))
    return [{**compte_public(c), "sessions": c.nb_sessions, "valide_par": c.valide_par} for c in comptes]


def demandes_en_attente(etab: Etablissement) -> int:
    return Compte.objects.filter(etablissement=etab, statut="en_attente").count()


def _exiger_compte(etab: Etablissement, compte_id: int) -> Compte:
    compte = (
        Compte.objects.select_related("etablissement", "etablissement__type")
        .filter(id=compte_id, etablissement=etab)
        .first()
    )
    if not compte:
        raise ErreurMetier("Compte introuvable.", 404)
    return compte


def _admins_actifs(etab: Etablissement) -> int:
    return Compte.objects.filter(etablissement=etab, role="admin", statut="actif").count()


def changer_statut(etab: Etablissement, compte_id: int, statut: str, par: Compte) -> dict:
    if statut not in ("actif", "refuse", "desactive"):
        raise ErreurMetier("Statut inconnu.")
    with transaction.atomic():
        compte = _exiger_compte(etab, compte_id)
        if compte.id == par.id and statut != "actif":
            raise ErreurMetier("Vous ne pouvez pas désactiver votre propre compte.", 409)
        if compte.role == "admin" and compte.statut == "actif" and statut != "actif" and _admins_actifs(etab) <= 1:
            raise ErreurMetier("Il doit rester au moins un administrateur actif.", 409)
        if compte.statut == "en_attente" and statut == "actif":
            compte.valide_par = par.nom
        compte.statut = statut
        compte.save(update_fields=["statut", "valide_par"])
        if statut != "actif":
            supprimer_sessions_compte(compte.id)
    return compte_public(compte)


def changer_role(etab: Etablissement, compte_id: int, role: str, par: Compte) -> dict:
    role_personnalise = None
    role_base = role
    if role.startswith("personnalise:"):
        try:
            role_personnalise = RolePersonnalise.objects.get(
                id=int(role.partition(":")[2]), etablissement=etab, role_base__isnull=True
            )
        except (ValueError, RolePersonnalise.DoesNotExist):
            raise ErreurMetier("Rôle personnalisé introuvable dans cette structure.", 404)
        role_base = role_personnalise.niveau_acces
    elif role not in ("infirmier", "medecin", "admin"):
        raise ErreurMetier("Rôle inconnu.")
    elif not RolePersonnalise.objects.filter(etablissement=etab, role_base=role).exists():
        raise ErreurMetier("Ce rôle n’est plus disponible dans cette structure.", 404)
    with transaction.atomic():
        compte = _exiger_compte(etab, compte_id)
        if compte.role == "admin" and role_base != "admin" and compte.statut == "actif" and _admins_actifs(etab) <= 1:
            raise ErreurMetier("Il doit rester au moins un administrateur actif.", 409)
        if compte.id == par.id and role_base != "admin":
            raise ErreurMetier("Demandez à un autre administrateur de modifier votre rôle.", 409)
        compte.role = role_base
        compte.role_personnalise = role_personnalise
        compte.save(update_fields=["role", "role_personnalise"])
    return compte_public(compte)


def lister_roles_personnalises(etab: Etablissement) -> list[dict]:
    return [
        {"id": role.id, "code": role.code, "nom": role.nom, "niveau_acces": role.role_base or role.niveau_acces}
        for role in RolePersonnalise.objects.filter(etablissement=etab)
    ]


def creer_role_personnalise(etab: Etablissement, nom: str, niveau_acces: str = "infirmier") -> dict:
    nom = nom.strip()
    if len(nom) < 2:
        raise ErreurMetier("Le nom du rôle doit contenir au moins 2 caractères.")
    if RolePersonnalise.objects.filter(etablissement=etab, nom__iexact=nom).exists():
        raise ErreurMetier("Un rôle porte déjà ce nom dans cette structure.", 409)
    try:
        with transaction.atomic():
            role, cree = RolePersonnalise.objects.get_or_create(
                etablissement=etab, nom=nom, defaults={"niveau_acces": niveau_acces}
            )
            if not cree:
                raise ErreurMetier("Un rôle porte déjà ce nom dans cette structure.", 409)
    except IntegrityError:
        raise ErreurMetier("Un rôle porte déjà ce nom dans cette structure.", 409)
    return {"id": role.id, "code": role.code, "nom": role.nom, "niveau_acces": role.niveau_acces}


def modifier_role_personnalise(etab: Etablissement, role_id: int, nom: str, niveau_acces: str | None = None) -> dict:
    nom = nom.strip()
    if len(nom) < 2 or len(nom) > 40:
        raise ErreurMetier("Le nom du rôle doit contenir entre 2 et 40 caractères.")
    role = RolePersonnalise.objects.filter(etablissement=etab, id=role_id).first()
    if not role:
        raise ErreurMetier("Rôle personnalisé introuvable dans cette structure.", 404)
    try:
        with transaction.atomic():
            role = RolePersonnalise.objects.select_for_update().get(id=role_id, etablissement=etab)
            if RolePersonnalise.objects.filter(etablissement=etab, nom__iexact=nom).exclude(id=role_id).exists():
                raise ErreurMetier("Un rôle porte déjà ce nom dans cette structure.", 409)
            role.nom = nom
            champs_modifies = ["nom"]
            if role.role_base is None and niveau_acces is not None:
                role.niveau_acces = niveau_acces
                champs_modifies.append("niveau_acces")
                Compte.objects.filter(etablissement=etab, role_personnalise=role).update(role=niveau_acces)
            role.save(update_fields=champs_modifies)
    except IntegrityError:
        raise ErreurMetier("Un rôle porte déjà ce nom dans cette structure.", 409)
    return {"id": role.id, "code": role.code, "nom": role.nom, "niveau_acces": role.role_base or role.niveau_acces}


def supprimer_role_personnalise(etab: Etablissement, role_id: int) -> list[int]:
    with transaction.atomic():
        role = RolePersonnalise.objects.select_for_update().filter(etablissement=etab, id=role_id).first()
        if not role:
            raise ErreurMetier("Rôle introuvable dans cette structure.", 404)
        comptes = Compte.objects.filter(etablissement=etab)
        if role.role_base:
            comptes = comptes.filter(role=role.role_base)
        else:
            comptes = comptes.filter(role_personnalise=role)
        ids_comptes = list(comptes.values_list("id", flat=True))
        comptes.update(role="infirmier", role_personnalise=None)
        role.delete()
    return ids_comptes


def supprimer_compte(etab: Etablissement, compte_id: int, par: Compte) -> None:
    """Supprime définitivement un compte et les données qui en dépendent."""
    with transaction.atomic():
        compte = _exiger_compte(etab, compte_id)
        if compte.id == par.id:
            raise ErreurMetier("Vous ne pouvez pas supprimer votre propre compte.", 409)
        if compte.role == "admin" and compte.statut == "actif" and _admins_actifs(etab) <= 1:
            raise ErreurMetier("Il doit rester au moins un administrateur actif.", 409)
        compte.delete()


def reinitialiser_mot_de_passe(etab: Etablissement, compte_id: int) -> str:
    """Génère un mot de passe provisoire (à changer à la prochaine connexion)."""
    provisoire = mot_de_passe_temporaire()
    with transaction.atomic():
        compte = _exiger_compte(etab, compte_id)
        compte.set_password(provisoire)
        compte.doit_changer = True
        compte.echecs = 0
        compte.bloque_jusqua = None
        compte.save(update_fields=["password", "doit_changer", "echecs", "bloque_jusqua"])
        supprimer_sessions_compte(compte.id)
    return provisoire


# ==========================================================================
# Chambres
# ==========================================================================
def lister_services(etab: Etablissement) -> list[dict]:
    return [{"id": service.id, "nom": service.nom} for service in ServiceEtablissement.objects.filter(etablissement=etab)]


def ajouter_service(etab: Etablissement, nom: str) -> dict:
    nom = " ".join(nom.split())
    if len(nom) < 2:
        raise ErreurMetier("Le nom du service doit contenir au moins 2 caractères.")
    try:
        with transaction.atomic():
            service = ServiceEtablissement.objects.create(etablissement=etab, nom=nom)
    except IntegrityError:
        raise ErreurMetier("Ce service existe déjà dans cette structure.", 409)
    return {"id": service.id, "nom": service.nom}


def modifier_service(etab: Etablissement, service_id: int, nom: str) -> dict:
    nom = " ".join(nom.split())
    if len(nom) < 2:
        raise ErreurMetier("Le nom du service doit contenir au moins 2 caractères.")
    try:
        with transaction.atomic():
            service = ServiceEtablissement.objects.select_for_update().filter(etablissement=etab, id=service_id).first()
            if not service:
                raise ErreurMetier("Service introuvable dans cette structure.", 404)
            ancien_nom = service.nom
            service.nom = nom
            service.save(update_fields=["nom"])
            Chambre.objects.filter(etablissement=etab, service__iexact=ancien_nom).update(service=nom)
    except IntegrityError:
        raise ErreurMetier("Un service porte déjà ce nom dans cette structure.", 409)
    return {"id": service.id, "nom": service.nom}


def supprimer_service(etab: Etablissement, service_id: int) -> None:
    with transaction.atomic():
        service = ServiceEtablissement.objects.select_for_update().filter(etablissement=etab, id=service_id).first()
        if not service:
            raise ErreurMetier("Service introuvable dans cette structure.", 404)
        Chambre.objects.filter(etablissement=etab, service__iexact=service.nom).update(service="")
        service.delete()


def _entier_en_tete(texte: str) -> int:
    """Comme CAST(… AS INTEGER) de SQLite : « 12B » → 12, « A1 » → 0."""
    m = re.match(r"\d+", texte)
    return int(m.group()) if m else 0


def _cle_tri_chambre(ch: Chambre):
    return (ch.service, _entier_en_tete(ch.numero), ch.numero)


def lister_chambres(etab: Etablissement, avec_codes: bool = False, avec_sejours: bool = False) -> list[dict]:
    chambres = sorted(Chambre.objects.filter(etablissement=etab), key=_cle_tri_chambre)
    sejours = sejours_actifs(etab) if avec_sejours else {}
    resultat = []
    for ch in chambres:
        d = chambre_dict(ch, avec_code=avec_codes)
        if avec_sejours:
            d["sejours"] = sejours.get(ch.numero, [])
        resultat.append(d)
    return resultat


def _chambre(etab: Etablissement, numero: str) -> Chambre:
    ch = Chambre.objects.select_related("etablissement__type").filter(etablissement=etab, numero=numero).first()
    if not ch:
        raise ErreurMetier(f"{etab.vocabulaire['lieu']} introuvable.", 404)
    return ch


def chambre_par_jeton(jeton: str) -> Chambre | None:
    """« 104-K7QM » → chambre 104 (de l'établissement concerné), si le code correspond."""
    if "-" not in jeton:
        return None
    numero, code = jeton.rsplit("-", 1)
    return (
        Chambre.objects.select_related("etablissement", "etablissement__type")
        .filter(numero=numero, code=code.strip().upper(), etablissement__actif=True)
        .first()
    )


def ajouter_chambre(etab: Etablissement, numero: str, libelle: str, service: str, lits: int) -> dict:
    v = etab.vocabulaire
    numero = numero.strip()
    if not 1 <= lits <= LITS_MAX:
        raise ErreurMetier(f"Nombre de {v['places'].lower()} : entre 1 et {LITS_MAX}.")
    if not numero or not re.match(r"^[A-Za-z0-9]{1,12}$", numero):
        raise ErreurMetier("Numéro : lettres et chiffres uniquement (12 au maximum).")
    if Chambre.objects.filter(etablissement=etab, numero=numero).exists():
        raise ErreurMetier(f"{v['lieu']} {numero} existe déjà.", 409)
    ch = Chambre.objects.create(
        etablissement=etab,
        numero=numero,
        libelle=libelle.strip() or f"{v['lieu']} {numero}",
        service=service.strip(),
        code=_code_chambre_libre(numero),
        lits=lits,
    )
    return chambre_dict(ch, complete=True)


def changer_lits(etab: Etablissement, numero: str, lits: int) -> dict:
    v = etab.vocabulaire
    if not 1 <= lits <= LITS_MAX:
        raise ErreurMetier(f"Nombre de {v['places'].lower()} : entre 1 et {LITS_MAX}.")
    with transaction.atomic():
        ch = _chambre(etab, numero)
        occupe = [s.lit for s in _sejours_actifs_chambre(ch) if s.lit > lits]
        if occupe:
            raise ErreurMetier(
                f"Impossible : {v['le_place']} {max(occupe)} n'est pas libre. "
                f"Enregistrez d'abord le départ de ce {v['beneficiaire'].lower()}.",
                409,
            )
        ch.lits = lits
        ch.save(update_fields=["lits"])
    return chambre_dict(ch, complete=True)


def changer_service_chambre(etab: Etablissement, numero: str, service: str) -> dict:
    service = " ".join(service.split())
    if service and not ServiceEtablissement.objects.filter(etablissement=etab, nom__iexact=service).exists():
        raise ErreurMetier("Choisissez un service de la liste ou ajoutez-le d’abord.", 404)
    ch = _chambre(etab, numero)
    ch.service = service
    ch.save(update_fields=["service"])
    return chambre_dict(ch, complete=True)


def changer_libelle_chambre(etab: Etablissement, numero: str, libelle: str) -> dict:
    ch = _chambre(etab, numero)
    libelle = " ".join(libelle.split())
    ch.libelle = libelle[:60] or f"{etab.vocabulaire['lieu']} {ch.numero}"
    ch.save(update_fields=["libelle"])
    return chambre_dict(ch, complete=True)


def regenerer_code(etab: Etablissement, numero: str) -> dict:
    ch = _chambre(etab, numero)
    ch.code = _code_chambre_libre(numero)
    ch.save(update_fields=["code"])
    return chambre_dict(ch, complete=True)


def supprimer_chambre(etab: Etablissement, numero: str) -> None:
    ch = _chambre(etab, numero)
    if Alerte.objects.filter(chambre=ch, statut__in=STATUTS_ACTIFS).exists():
        raise ErreurMetier(f"Impossible : un appel est en cours pour {etab.vocabulaire['le_lieu']} {numero}.", 409)
    ch.delete()  # séjours, téléphones et historique des appels avec


# ==========================================================================
# Séjours
# ==========================================================================
def _valider_sortie_prevue(valeur: str | None) -> datetime | None:
    """Date de sortie prévue (ISO 8601) : dans le futur, et dans moins d'un an."""
    if not valeur:
        return None
    try:
        date = datetime.fromisoformat(valeur.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ErreurMetier("Date de sortie invalide.")
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    t = maintenant()
    if date <= t + timedelta(minutes=1):
        raise ErreurMetier("La date de sortie doit être dans le futur.")
    if date > t + SORTIE_PREVUE_MAX:
        raise ErreurMetier("La date de sortie doit être dans moins d'un an.")
    return date.astimezone(timezone.utc).replace(microsecond=0)


def _sejours_actifs_qs():
    return Sejour.objects.select_related("chambre").filter(sortie_le__isnull=True, expire_le__gt=maintenant())


def _sejours_actifs_chambre(ch: Chambre) -> list[Sejour]:
    return list(_sejours_actifs_qs().filter(chambre=ch).order_by("lit"))


def _sejour_actif_lit(ch: Chambre, lit: int) -> Sejour | None:
    return _sejours_actifs_qs().filter(chambre=ch, lit=lit).order_by("-admis_le").first()


def sejours_actifs(etab: Etablissement) -> dict[str, list[dict]]:
    """Patients admis, regroupés par salle et triés par lit."""
    resultat: dict[str, list[dict]] = {}
    for s in _sejours_actifs_qs().filter(chambre__etablissement=etab).order_by("chambre__numero", "lit"):
        resultat.setdefault(s.chambre.numero, []).append(sejour_public(s))
    return resultat


def _code_libre(ch: Chambre) -> str:
    """Code à 4 chiffres différent de ceux des autres lits de la salle."""
    pris = {s.code for s in _sejours_actifs_chambre(ch)}
    while True:
        code = f"{secrets.randbelow(10_000):04d}"
        if code not in pris:
            return code


def _exiger_lit(etab: Etablissement, numero: str, lit: int) -> Chambre:
    ch = _chambre(etab, numero)
    if not 1 <= lit <= ch.lits:
        v = etab.vocabulaire
        raise ErreurMetier(f"{maj(v['le_lieu'])} {numero} compte {ch.lits} {v['places'].lower()}.", 400)
    return ch


def admettre(etab: Etablissement, numero: str, lit: int, initiales: str, par: str, sortie_prevue: str | None) -> dict:
    """Ouvre un séjour sur un lit et renvoie le code à donner au patient."""
    initiales = re.sub(r"[^A-Za-zÀ-ÿ. -]", "", initiales).strip().upper()[:30]
    prevue = _valider_sortie_prevue(sortie_prevue)
    t = maintenant().replace(microsecond=0)
    with transaction.atomic():
        ch = _exiger_lit(etab, numero, lit)
        if _sejour_actif_lit(ch, lit):
            raise ErreurMetier(f"{maj(etab.vocabulaire['le_place'])} {lit} n'est pas libre.", 409)
        s = Sejour.objects.create(
            id=uuid.uuid4().hex,
            chambre=ch,
            lit=lit,
            code=_code_libre(ch),
            initiales=initiales,
            admis_le=t,
            admis_par=par,
            expire_le=prevue or t + duree_sejour(),
            sortie_prevue=prevue,
        )
        Chambre.objects.filter(id=ch.id).update(essais_sejour=0)
    return sejour_public(s)


def _exiger_sejour_lit(etab: Etablissement, numero: str, lit: int) -> Sejour:
    s = _sejour_actif_lit(_chambre(etab, numero), lit)
    if not s:
        v = etab.vocabulaire
        raise ErreurMetier(f"Aucun {v['beneficiaire'].lower()} sur {v['le_place']} {lit}.", 409)
    return s


def changer_code_sejour(etab: Etablissement, numero: str, lit: int) -> dict:
    """Nouveau code (si l'ancien a circulé) : le téléphone du patient devra le saisir."""
    with transaction.atomic():
        s = _exiger_sejour_lit(etab, numero, lit)
        s.code = _code_libre(s.chambre)
        s.save(update_fields=["code"])
        AppareilPatient.objects.filter(sejour=s).delete()
        Chambre.objects.filter(id=s.chambre_id).update(essais_sejour=0)
    return sejour_public(s)


def modifier_sortie_prevue(etab: Etablissement, numero: str, lit: int, sortie_prevue: str | None) -> dict:
    """Change (ou retire) la date de sortie prévue d'un patient en cours de séjour."""
    prevue = _valider_sortie_prevue(sortie_prevue)
    with transaction.atomic():
        s = _exiger_sejour_lit(etab, numero, lit)
        s.sortie_prevue = prevue
        s.expire_le = prevue or maintenant().replace(microsecond=0) + duree_sejour()
        s.save(update_fields=["sortie_prevue", "expire_le"])
    return sejour_public(s)


def _terminer_alertes_sejour(s: Sejour, t: datetime, par: str) -> None:
    Alerte.objects.filter(sejour=s, statut__in=STATUTS_ACTIFS).update(
        statut="terminee", termine_le=t, termine_par=par
    )


def cloturer_sejours_expires() -> list[dict]:
    """Sorties automatiques (tous établissements) : séjours dont la date de sortie est passée.
    Clôture aussi leurs appels restés ouverts. Renvoie les séjours clôturés."""
    t = maintenant()
    clotures = []
    with transaction.atomic():
        for s in Sejour.objects.select_related("chambre__etablissement__type").filter(
            sortie_le__isnull=True, expire_le__lte=t
        ):
            if not Sejour.objects.filter(id=s.id, sortie_le__isnull=True).update(
                sortie_le=s.expire_le, sortie_par="Sortie automatique"
            ):
                continue  # déjà clôturé par un autre processus
            _terminer_alertes_sejour(s, t, "Sortie automatique")
            clotures.append(
                {
                    "etablissement_id": s.chambre.etablissement_id,
                    "chambre_libelle": s.chambre.libelle,
                    "lit": s.lit,
                    "place": s.chambre.etablissement.vocabulaire["place"],
                }
            )
    return clotures


def sortie(etab: Etablissement, numero: str, lit: int, par: str) -> dict:
    """Clôture le séjour du lit : le téléphone de ce patient ne peut plus appeler."""
    with transaction.atomic():
        s = _exiger_sejour_lit(etab, numero, lit)
        t = maintenant()
        s.sortie_le = t
        s.sortie_par = par
        s.save(update_fields=["sortie_le", "sortie_par"])
        _terminer_alertes_sejour(s, t, par)  # un appel resté ouvert est clôturé avec le séjour
    return sejour_public(s)


def activer_appareil(ch: Chambre, code: str) -> str:
    """Le patient saisit son code : son téléphone est lié à SON séjour (donc à son lit)."""
    v = ch.etablissement.vocabulaire
    code = re.sub(r"\D", "", code)
    sejours = _sejours_actifs_chambre(ch)
    if not sejours:
        raise ErreurMetier(f"L'accès n'est pas encore ouvert ici. Demandez {v['a_intervenant']} de l'activer.", 409)
    ch.refresh_from_db(fields=["essais_sejour"])
    if ch.essais_sejour >= ESSAIS_CODE_SALLE_MAX:
        raise ErreurMetier(f"Trop d'essais. Demandez un nouveau code {v['a_intervenant']}.", 429)
    sejour = next((s for s in sejours if hmac.compare_digest(code, s.code)), None)
    if not sejour:
        Chambre.objects.filter(id=ch.id).update(essais_sejour=ch.essais_sejour + 1)
        raise ErreurMetier(f"Code incorrect. Vérifiez le code donné par {v['l_intervenant']}.", 401)
    jeton = nouveau_jeton()
    AppareilPatient.objects.create(empreinte=empreinte_jeton(jeton), sejour=sejour)
    return jeton


def appareil(ch: Chambre, jeton: str | None) -> tuple[str, Sejour | None]:
    """
    Statut du téléphone du patient dans cette salle, et son séjour s'il est actif :
      actif        : lié à un séjour en cours → peut appeler (pour son lit)
      code_requis  : des patients sont admis, ce téléphone n'a pas (ou plus) de code valide
      termine      : ce téléphone appartenait à un séjour clôturé (patient sorti)
      libre        : aucun patient admis dans la salle
    """
    lie = None
    if jeton:
        a = AppareilPatient.objects.select_related("sejour", "sejour__chambre").filter(
            empreinte=empreinte_jeton(jeton)
        ).first()
        lie = a.sejour if a else None
    if lie and lie.chambre_id == ch.id:
        if lie.sortie_le is None and lie.expire_le > maintenant():
            return "actif", lie
        return "termine", None
    return ("code_requis" if _sejours_actifs_chambre(ch) else "libre"), None


# ==========================================================================
# Appels (alertes)
# ==========================================================================
def alerte_active_sejour(sejour_id: str) -> dict | None:
    return alerte_dict(
        _alertes().filter(sejour_id=sejour_id, statut__in=STATUTS_ACTIFS).order_by("-cree_le").first()
    )


def creer_alerte(s: Sejour) -> tuple[dict, bool]:
    """Crée l'appel d'un patient. S'il a déjà un appel en cours, on le renvoie (pas de doublon)."""
    existante = alerte_active_sejour(s.id)
    if existante:
        return existante, False
    a = Alerte.objects.create(
        id=uuid.uuid4().hex, chambre=s.chambre, lit=s.lit, sejour=s, statut="en_attente", cree_le=maintenant()
    )
    return alerte_dict(_alertes().get(id=a.id)), True


def _exiger_alerte(etab: Etablissement, alerte_id: str) -> Alerte:
    a = _alertes().filter(id=alerte_id, chambre__etablissement=etab).first()
    if not a:
        raise ErreurMetier("Appel introuvable.", 404)
    return a


def accuser_reception(etab: Etablissement, alerte_id: str, infirmier: str) -> dict:
    _exiger_alerte(etab, alerte_id)
    # La condition sur le statut garantit qu'une seule infirmière « gagne » si deux appuient en même temps.
    modifie = Alerte.objects.filter(id=alerte_id, statut="en_attente").update(
        statut="prise_en_charge", accuse_le=maintenant(), accuse_par=infirmier
    )
    a = _exiger_alerte(etab, alerte_id)
    if not modifie:
        if a.statut == "prise_en_charge":
            raise ErreurMetier(f"Déjà pris en charge par {a.accuse_par}.", 409)
        raise ErreurMetier("Cet appel n'est plus actif.", 409)
    return alerte_dict(a)


def terminer(etab: Etablissement, alerte_id: str, infirmier: str) -> dict:
    _exiger_alerte(etab, alerte_id)
    modifie = Alerte.objects.filter(id=alerte_id, statut="prise_en_charge").update(
        statut="terminee", termine_le=maintenant(), termine_par=infirmier
    )
    a = _exiger_alerte(etab, alerte_id)
    if not modifie:
        if a.statut == "en_attente":
            raise ErreurMetier("Accusez d'abord réception de l'appel.", 409)
        raise ErreurMetier("Cet appel n'est plus actif.", 409)
    return alerte_dict(a)


def annuler_sejour(sejour_id: str) -> dict | None:
    """Le patient annule son appel en cours (s'il y en a un)."""
    a = _alertes().filter(sejour_id=sejour_id, statut__in=STATUTS_ACTIFS).order_by("-cree_le").first()
    if not a:
        return None
    Alerte.objects.filter(id=a.id, statut__in=STATUTS_ACTIFS).update(statut="annulee", annule_le=maintenant())
    return alerte_dict(_alertes().get(id=a.id))


def alertes_visibles(etab: Etablissement, heures: int = 12, limite_historique: int = 25) -> list[dict]:
    """Appels en cours + historique récent, pour le tableau des soignants."""
    base = _alertes().filter(chambre__etablissement=etab)
    actives = base.filter(statut__in=STATUTS_ACTIFS).order_by("cree_le")
    historique = base.filter(
        statut__in=("terminee", "annulee"), cree_le__gte=maintenant() - timedelta(hours=heures)
    ).order_by("-cree_le")[:limite_historique]
    return [alerte_dict(a) for a in actives] + [alerte_dict(a) for a in historique]


def statistiques(etab: Etablissement) -> dict:
    """Indicateurs des dernières 24 h."""
    lignes = Alerte.objects.filter(
        chambre__etablissement=etab, cree_le__gte=maintenant() - timedelta(hours=24)
    ).exclude(statut="annulee").values_list("cree_le", "accuse_le")
    lignes = list(lignes)
    delais = [(accuse - cree).total_seconds() for cree, accuse in lignes if accuse]
    return {
        "appels_24h": len(lignes),
        "delai_moyen_s": round(sum(delais) / len(delais)) if delais else None,
        "delai_max_s": round(max(delais)) if delais else None,
    }


# ==========================================================================
# Messages
# ==========================================================================
def _verifier_texte(texte: str) -> str:
    texte = texte.strip()
    if not texte:
        raise ErreurMetier("Message vide.")
    if len(texte) > 500:
        raise ErreurMetier("Message trop long (500 caractères maximum).")
    return texte


def messages(etab: Etablissement, limite: int = 80, compte_id: int | None = None, groupe_id: int | None = None) -> list[dict]:
    lignes = Message.objects.filter(etablissement=etab, groupe_id=groupe_id).order_by("-id")[:limite]
    return [message_dict(m, compte_id) for m in reversed(list(lignes)) if compte_id is None or compte_id not in m.masque_par]


def verifier_groupe_transmission(compte: Compte, groupe_id: int) -> GroupeTransmission:
    groupe = GroupeTransmission.objects.filter(id=groupe_id, etablissement=compte.etablissement).first()
    if not groupe:
        raise ErreurMetier("Ce groupe est introuvable.", 404)
    if groupe.code == "medecins":
        if compte.role not in ("medecin", "admin"):
            raise ErreurMetier("Ce groupe est réservé aux médecins.", 403)
    elif compte.role != "admin" and not groupe.membres.filter(id=compte.id).exists():
        raise ErreurMetier("Vous ne faites pas partie de ce groupe.", 403)
    return groupe


def _membre_groupe_dict(compte: Compte) -> dict:
    return {
        "id": compte.id,
        "nom": compte.nom,
        "role": compte.role,
        "role_personnalise": (
            {"code": compte.role_personnalise.code, "nom": compte.role_personnalise.nom, "niveau_acces": compte.role_personnalise.niveau_acces}
            if compte.role_personnalise_id else None
        ),
    }


def groupes_transmission(compte: Compte) -> list[dict]:
    medecins, _ = GroupeTransmission.objects.get_or_create(
        etablissement=compte.etablissement,
        code="medecins",
        defaults={"nom": "Médecins"},
    )
    actifs = Compte.objects.filter(etablissement=compte.etablissement, statut="actif").select_related("role_personnalise").order_by("nom", "id")
    resultat = [{
        "id": 0,
        "nom": "Équipe",
        "code": "equipe",
        "ajout_membres_par_tous": False,
        "membres": [_membre_groupe_dict(membre) for membre in actifs],
        "peut_ajouter": False,
        "systeme": True,
    }]
    if compte.role in ("medecin", "admin"):
        membres_medecins = actifs.filter(role="medecin")
        resultat.append({
            "id": medecins.id,
            "nom": medecins.nom,
            "code": "medecins",
            "ajout_membres_par_tous": False,
            "membres": [_membre_groupe_dict(membre) for membre in membres_medecins],
            "peut_ajouter": False,
            "systeme": True,
        })
    groupes = GroupeTransmission.objects.filter(etablissement=compte.etablissement, code__isnull=True).prefetch_related("membres")
    for groupe in groupes:
        est_admin = compte.role == "admin"
        membres = list(groupe.membres.filter(statut="actif").order_by("nom", "id"))
        est_membre = any(membre.id == compte.id for membre in membres)
        if not est_admin and not est_membre:
            continue
        peut_ajouter = est_admin or (est_membre and groupe.ajout_membres_par_tous)
        resultat.append({
            "id": groupe.id,
            "nom": groupe.nom,
            "code": None,
            "ajout_membres_par_tous": groupe.ajout_membres_par_tous,
            "membres": [_membre_groupe_dict(membre) for membre in membres],
            "membres_disponibles": (
                [_membre_groupe_dict(membre) for membre in actifs.exclude(id__in=[m.id for m in membres])]
                if peut_ajouter else []
            ),
            "peut_ajouter": peut_ajouter,
            "systeme": False,
        })
    return resultat


def creer_groupe_transmission(compte: Compte, nom: str, membres_ids: list[int], ajout_membres_par_tous: bool) -> GroupeTransmission:
    nom = nom.strip()
    if len(nom) < 2 or len(nom) > 60:
        raise ErreurMetier("Le nom du groupe doit contenir de 2 à 60 caractères.")
    if GroupeTransmission.objects.filter(etablissement=compte.etablissement, code__isnull=True).count() >= 20:
        raise ErreurMetier("La limite de 20 groupes personnalisés est atteinte.", 409)
    membres_ids = set(membres_ids)
    membres_ids.add(compte.id)
    membres = list(Compte.objects.filter(etablissement=compte.etablissement, statut="actif", id__in=membres_ids))
    if len(membres) != len(membres_ids):
        raise ErreurMetier("Un membre sélectionné est introuvable ou inactif.", 400)
    groupe = GroupeTransmission.objects.create(
        etablissement=compte.etablissement, nom=nom,
        ajout_membres_par_tous=ajout_membres_par_tous, cree_par=compte,
    )
    groupe.membres.set(membres)
    return groupe


def modifier_groupe_transmission(groupe: GroupeTransmission, nom: str | None = None, ajout_membres_par_tous: bool | None = None) -> GroupeTransmission:
    champs = []
    if nom is not None:
        nom = nom.strip()
        if len(nom) < 2 or len(nom) > 60:
            raise ErreurMetier("Le nom du groupe doit contenir de 2 à 60 caractères.")
        groupe.nom = nom
        champs.append("nom")
    if ajout_membres_par_tous is not None:
        groupe.ajout_membres_par_tous = ajout_membres_par_tous
        champs.append("ajout_membres_par_tous")
    if champs:
        groupe.save(update_fields=champs)
    return groupe


def modifier_membre_groupe(groupe: GroupeTransmission, compte: Compte, cible_id: int, ajouter: bool) -> None:
    if groupe.code:
        raise ErreurMetier("Les membres de ce groupe système sont définis par leur rôle.", 409)
    est_membre = groupe.membres.filter(id=compte.id).exists()
    if compte.role != "admin" and (not ajouter or not groupe.ajout_membres_par_tous or not est_membre):
        raise ErreurMetier("Seuls les administrateurs peuvent gérer les membres de ce groupe.", 403)
    cible = Compte.objects.filter(id=cible_id, etablissement=compte.etablissement, statut="actif").first()
    if not cible:
        raise ErreurMetier("Ce membre est introuvable ou inactif.", 404)
    if ajouter:
        groupe.membres.add(cible)
    else:
        groupe.membres.remove(cible)


def supprimer_message_equipe(message_id: int, compte: Compte, pour_tous: bool) -> dict:
    with transaction.atomic():
        message = Message.objects.select_for_update().filter(id=message_id, etablissement=compte.etablissement).first()
        if not message:
            raise ErreurMetier("Ce message est introuvable ou déjà supprimé.", 404)
        if message.groupe_id:
            verifier_groupe_transmission(compte, message.groupe_id)
        if not pour_tous:
            if compte.id not in message.masque_par:
                message.masque_par = [*message.masque_par, compte.id]
                message.save(update_fields=["masque_par"])
            return {"id": message.id, "pour_tous": False}
        if message.auteur_compte_id != compte.id:
            raise ErreurMetier("Vous pouvez supprimer pour tous uniquement vos propres messages.", 403)
        if message.cree_le < maintenant() - timedelta(hours=13):
            raise ErreurMetier("Le délai de 13 heures pour supprimer ce message pour tous est dépassé.", 409)
        if message.type == "audio" and (
            not message.audio or EcouteVocalEquipe.objects.filter(message=message, ecoute_le__isnull=False).exists()
        ):
            raise ErreurMetier("Ce vocal a déjà été écouté. Vous pouvez seulement le supprimer pour vous.", 409)
        if message.audio:
            message.audio.storage.delete(message.audio.name)
        message.delete()
        return {"id": message_id, "pour_tous": True}


def ajouter_message(etab: Etablissement, auteur: str, texte: str, auteur_id: int | None = None, groupe: GroupeTransmission | None = None) -> dict:
    m = Message.objects.create(etablissement=etab, groupe=groupe, auteur=auteur[:60], auteur_compte_id=auteur_id, texte=_verifier_texte(texte))
    return message_dict(m, auteur_id)


def ajouter_vocal_equipe(etab: Etablissement, auteur: str, auteur_id: int, audio, audio_type: str, groupe: GroupeTransmission | None = None) -> dict:
    if not audio:
        raise ErreurMetier("L'enregistrement vocal est vide.")
    m = Message.objects.create(etablissement=etab, groupe=groupe, auteur=auteur[:60], auteur_compte_id=auteur_id,
                               texte="", type="audio", audio=audio, audio_type=audio_type,
                               vocal_expire_le=maintenant() + timedelta(days=30))
    if groupe and groupe.code == "medecins":
        destinataires = Compte.objects.filter(
            etablissement=etab, statut="actif",
        ).filter(Q(role="medecin") | Q(role="admin")).exclude(id=auteur_id).values_list("id", flat=True)
    elif groupe:
        destinataires = Compte.objects.filter(etablissement=etab, statut="actif").filter(
            Q(groupes_transmission=groupe) | Q(role="admin")
        ).exclude(id=auteur_id).values_list("id", flat=True)
    else:
        destinataires = Compte.objects.filter(
            etablissement=etab, statut="actif", role__in=("infirmier", "medecin", "admin")
        ).exclude(id=auteur_id).values_list("id", flat=True)
    EcouteVocalEquipe.objects.bulk_create(
        [EcouteVocalEquipe(message=m, compte_id=compte_id) for compte_id in destinataires]
    )
    return message_dict(m, auteur_id)


@transaction.atomic
def confirmer_ecoute_vocal_equipe(message_id: int, compte: Compte) -> bool:
    message = Message.objects.select_for_update().filter(
        id=message_id, etablissement=compte.etablissement, type="audio"
    ).first()
    if not message:
        raise ErreurMetier("Message vocal introuvable.", 404)
    if message.groupe_id:
        verifier_groupe_transmission(compte, message.groupe_id)
    if message.auteur_compte_id == compte.id:
        return False
    if not message.audio:
        return True

    ecoute = EcouteVocalEquipe.objects.filter(message=message, compte=compte).first()
    if not ecoute:
        # Les vocaux crÃ©Ã©s avant l'activation du suivi reÃ§oivent un instantanÃ© des membres actifs.
        if message.groupe_id and message.groupe.code == "medecins":
            destinataires = Compte.objects.filter(
                etablissement=message.etablissement, statut="actif",
            ).filter(Q(role="medecin") | Q(role="admin")).exclude(id=message.auteur_compte_id).values_list("id", flat=True)
        elif message.groupe_id:
            destinataires = Compte.objects.filter(etablissement=message.etablissement, statut="actif").filter(
                Q(groupes_transmission=message.groupe) | Q(role="admin")
            ).exclude(id=message.auteur_compte_id).values_list("id", flat=True)
        else:
            destinataires = Compte.objects.filter(
                etablissement=message.etablissement,
                statut="actif",
                role__in=("infirmier", "medecin", "admin"),
            ).exclude(id=message.auteur_compte_id).values_list("id", flat=True)
        EcouteVocalEquipe.objects.bulk_create(
            [EcouteVocalEquipe(message=message, compte_id=compte_id) for compte_id in destinataires],
            ignore_conflicts=True,
        )
        ecoute = EcouteVocalEquipe.objects.filter(message=message, compte=compte).first()
    if not ecoute:
        raise ErreurMetier("Ce vocal n'est pas destinÃ© Ã  votre compte.", 403)
    if ecoute.ecoute_le is None:
        ecoute.ecoute_le = maintenant()
        ecoute.save(update_fields=["ecoute_le"])

    restant = EcouteVocalEquipe.objects.filter(
        message=message, compte__statut="actif", ecoute_le__isnull=True
    ).exists()
    destinataires_actifs = EcouteVocalEquipe.objects.filter(
        message=message, compte__statut="actif"
    ).exists()
    if destinataires_actifs and not restant:
        fichier = message.audio
        nom_fichier = fichier.name
        stockage = fichier.storage
        stockage.delete(nom_fichier)
        if stockage.exists(nom_fichier):
            raise ErreurMetier("Le vocal n'a pas pu Ãªtre supprimÃ© du stockage.", 500)
        message.audio = None
        message.save(update_fields=["audio"])
    return not bool(message.audio)


def purger_vocaux_equipe_expires() -> tuple[int, int]:
    """Supprime les fichiers de transmissions arrivés à leur échéance de 30 jours."""
    date_limite = maintenant()
    ids = list(Message.objects.filter(
        type="audio", audio__gt="", vocal_expire_le__lte=date_limite
    ).values_list("id", flat=True))
    supprimes = 0
    echecs = 0
    for message_id in ids:
        with transaction.atomic():
            message = Message.objects.select_for_update().filter(
                id=message_id, type="audio", audio__gt="", vocal_expire_le__lte=date_limite
            ).first()
            if not message:
                continue
            fichier = message.audio
            try:
                nom_fichier = fichier.name
                stockage = fichier.storage
                stockage.delete(nom_fichier)
                if stockage.exists(nom_fichier):
                    echecs += 1
                    continue
                message.audio = None
                message.save(update_fields=["audio"])
                supprimes += 1
            except Exception:
                echecs += 1
    return supprimes, echecs


def partenaire_medical(compte: Compte, autre_id: int) -> Compte:
    """Messagerie privée : entre médecins et infirmiers actifs du même établissement."""

    def role_medical(role: str) -> str | None:
        return {"infirmier": "infirmier", "medecin": "medecin", "admin": "medecin"}.get(role)

    v = compte.etablissement.vocabulaire
    refus = f"La messagerie privée est réservée aux {v['role_medecin'].lower()}s et {v['role_infirmier'].lower()}s."
    if role_medical(compte.role) is None:
        raise ErreurMetier(refus, 403)
    autre = Compte.objects.filter(id=autre_id, etablissement_id=compte.etablissement_id).first()
    if not autre or autre.statut != "actif":
        raise ErreurMetier("Ce compte est introuvable ou indisponible.", 404)
    if role_medical(autre.role) is None:
        raise ErreurMetier(refus, 403)
    return autre


def messages_prives(compte_id: int, autre_id: int, limite: int = 100) -> list[dict]:
    lignes = _messages_prives().filter(
        Q(expediteur_id=compte_id, destinataire_id=autre_id)
        | Q(expediteur_id=autre_id, destinataire_id=compte_id)
    ).order_by("-id")[:limite]
    return [message_prive_dict(m, compte_id) for m in reversed(list(lignes)) if compte_id not in m.masque_par]


def supprimer_message_prive(message_id: int, compte: Compte, pour_tous: bool) -> dict:
    with transaction.atomic():
        message = MessagePrive.objects.select_for_update().filter(
            id=message_id,
            expediteur__etablissement_id=compte.etablissement_id,
            destinataire__etablissement_id=compte.etablissement_id,
        ).filter(Q(expediteur=compte) | Q(destinataire=compte)).first()
        if not message:
            raise ErreurMetier("Ce message est introuvable ou déjà supprimé.", 404)
        if not pour_tous:
            if compte.id not in message.masque_par:
                message.masque_par = [*message.masque_par, compte.id]
                message.save(update_fields=["masque_par"])
            return {"id": message.id, "autre_id": message.destinataire_id if message.expediteur_id == compte.id else message.expediteur_id, "pour_tous": False}
        if message.expediteur_id != compte.id:
            raise ErreurMetier("Vous pouvez supprimer pour tous uniquement vos propres messages.", 403)
        if message.cree_le < maintenant() - timedelta(hours=13):
            raise ErreurMetier("Le délai de 13 heures pour supprimer ce message pour tous est dépassé.", 409)
        if message.type == "audio" and not message.audio:
            raise ErreurMetier("Ce vocal a déjà été écouté. Vous pouvez seulement le supprimer pour vous.", 409)
        autre_id = message.destinataire_id
        if message.audio:
            message.audio.storage.delete(message.audio.name)
        message.delete()
        return {"id": message_id, "autre_id": autre_id, "pour_tous": True}


def appels_manques_non_lus(destinataire_id: int) -> list[dict]:
    lignes = _messages_prives().filter(
        destinataire_id=destinataire_id, type="appel_manque", lu_le__isnull=True
    ).order_by("id")
    return [message_prive_dict(m) for m in lignes]


def _ajouter_message_prive(expediteur_id: int, destinataire_id: int, texte: str, type_message: str) -> dict:
    m = MessagePrive.objects.create(
        expediteur_id=expediteur_id,
        destinataire_id=destinataire_id,
        texte=_verifier_texte(texte),
        type=type_message,
    )
    return message_prive_dict(_messages_prives().get(id=m.id), expediteur_id)


def ajouter_message_prive(expediteur_id: int, destinataire_id: int, texte: str) -> dict:
    return _ajouter_message_prive(expediteur_id, destinataire_id, texte, "texte")


def ajouter_appel_manque(expediteur_id: int, destinataire_id: int) -> dict:
    return _ajouter_message_prive(expediteur_id, destinataire_id, "Appel manqué", "appel_manque")


def ajouter_vocal_prive(expediteur_id: int, destinataire_id: int, audio, audio_type: str) -> dict:
    if not audio:
        raise ErreurMetier("L'enregistrement vocal est vide.")
    m = MessagePrive.objects.create(
        expediteur_id=expediteur_id, destinataire_id=destinataire_id, texte="", type="audio",
        audio=audio, audio_type=audio_type,
    )
    return message_prive_dict(_messages_prives().get(id=m.id), expediteur_id)


def vocal_prive(message_id: int, compte_id: int, autre_id: int) -> MessagePrive | None:
    return MessagePrive.objects.filter(
        Q(expediteur_id=compte_id, destinataire_id=autre_id)
        | Q(expediteur_id=autre_id, destinataire_id=compte_id),
        id=message_id,
        type="audio",
    ).first()


def supprimer_vocal_apres_ecoute(message_id: int, destinataire_id: int, expediteur_id: int) -> bool:
    message = MessagePrive.objects.filter(
        id=message_id, expediteur_id=expediteur_id, destinataire_id=destinataire_id, type="audio"
    ).first()
    if not message:
        raise ErreurMetier("Ce vocal ne vous est pas destiné.", 403)
    if message.audio:
        fichier = message.audio
        nom_fichier = fichier.name
        stockage = fichier.storage
        stockage.delete(nom_fichier)
        if stockage.exists(nom_fichier):
            raise ErreurMetier("Le vocal n'a pas pu être supprimé du stockage.", 500)
        message.audio = None
        message.save(update_fields=["audio"])
    return True


def marquer_messages_prives_lus(lecteur_id: int, expediteur_id: int) -> dict:
    with transaction.atomic():
        ids = list(
            MessagePrive.objects.filter(
                expediteur_id=expediteur_id, destinataire_id=lecteur_id, lu_le__isnull=True
            ).values_list("id", flat=True)
        )
        if not ids:
            return {"ids": [], "lu_le": None}
        lu_le = maintenant().replace(microsecond=0)
        MessagePrive.objects.filter(id__in=ids, lu_le__isnull=True).update(lu_le=lu_le)
    return {"ids": ids, "lu_le": iso(lu_le)}


# ---------------------------------------------------------------- urgences
def ajouter_urgence(message_id: int, destinataire_id: int) -> None:
    Urgence.objects.update_or_create(
        message_id=message_id,
        defaults={"destinataire_id": destinataire_id, "actif": True, "cree_le": maintenant()},
    )


def clore_urgence(message_id: int, ferme_par: str | None = None) -> dict | None:
    u = Urgence.objects.filter(message_id=message_id, actif=True).first()
    if not u:
        return None
    ferme_le = maintenant()
    Urgence.objects.filter(message_id=message_id).update(actif=False, ferme_par=ferme_par, ferme_le=ferme_le)
    return {
        "message_id": u.message_id,
        "destinataire_id": u.destinataire_id,
        "actif": 1,
        "cree_le": iso(u.cree_le),
        "ferme_par": ferme_par,
        "ferme_le": iso(ferme_le),
    }


def urgence_par_message(message_id: int) -> Urgence | None:
    return Urgence.objects.filter(message_id=message_id).first()


def urgences_actives(destinataire_id: int) -> list[dict]:
    """Urgences actives destinées à un compte."""
    lignes = Urgence.objects.select_related("message", "message__expediteur").filter(
        actif=True, destinataire_id=destinataire_id
    )
    return [
        {
            "message_id": u.message_id,
            "destinataire_id": u.destinataire_id,
            "expediteur_id": u.message.expediteur_id,
            "expediteur_nom": u.message.expediteur.nom,
            "expediteur_role": u.message.expediteur.role,
            "texte": u.message.texte,
            "cree_le": iso(u.message.cree_le),
        }
        for u in lignes
    ]
