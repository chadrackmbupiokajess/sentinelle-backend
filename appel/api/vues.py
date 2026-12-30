"""
Routes de l'API Sentinelle (mêmes adresses et mêmes réponses que l'ancien backend FastAPI).

  • Bornes patient   : /api/bornes/{chambre}-{code}/…            (publiques, protégées par le code de porte)
  • Soignants        : /api/…                                      (jeton de session)
  • Administrateurs  : /api/admin/…                                (rôle admin, dans leur établissement)
  • Temps réel AJAX  : /api/temps-reel/soignant, /api/temps-reel/borne/{jeton}
"""

from __future__ import annotations

from django.db.models import Q
from django.http import HttpResponse
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.response import Response

from .. import push, push_mobile, services, temps_reel
from ..outils import (
    ErreurMetier,
    ip,
    lim_appel_ip,
    lim_appel_lit,
    lim_code_faux_ip,
    lim_connexion_ip,
    lim_etablissement_faux_ip,
    lim_inscription_ip,
    lim_sejour_faux_ip,
)
from . import serializers as s
from .authentification import EstAdministrateur, EstSoignant, jeton_de

TYPES_AUDIO_AUTORISES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav"}

def message_statut(statut: str, v: dict) -> str:
    return {
        "libre": f"L'accès n'est pas encore ouvert ici. Demandez {v['a_intervenant']} de l'activer.",
        "code_requis": f"Entrez le code donné par {v['l_intervenant']}.",
        "termine": f"Votre {v['sejour']} est terminé : les appels ne sont plus possibles depuis ce téléphone.",
    }[statut]


def _etab(requete):
    return requete.user.etablissement


def _diffuser(requete) -> None:
    temps_reel.publier(requete.user.etablissement_id)


# ==========================================================================
# Généralités et authentification
# ==========================================================================
@api_view(["GET"])
def sante(requete):
    return Response({"ok": True})


@api_view(["GET"])
def config(requete):
    return Response({"premier_compte": services.premier_compte(), "vapid_public_key": push.cle_publique()})


@api_view(["GET"])
def version_mobile(requete):
    """Informations publiques permettant à JSTL de signaler une nouvelle version Android."""
    from django.conf import settings

    return Response({
        "version": settings.SENTINELLE_VERSION_MOBILE,
        "apk_url": settings.SENTINELLE_APK_URL,
    })


@api_view(["GET"])
def etablissement_public(requete, adresse: str):
    """Page d'un établissement (localhost:3000/<adresse>) : nom, type et vocabulaire."""
    etab = services.etablissement_par_adresse(adresse)
    return Response({**services.etablissement_public(etab), "active": bool(etab.active_le)})


@api_view(["POST"])
def verifier_code_acces_etablissement(requete):
    adresse = ip(requete)
    if lim_etablissement_faux_ip.depasse(adresse):
        raise ErreurMetier("Trop de codes incorrects. Réessayez plus tard.", 429)
    d = s.valider(s.CodeAccesEtablissement, requete.data)
    try:
        etab = services.etablissement_par_code_acces(d["code"])
    except ErreurMetier:
        lim_etablissement_faux_ip.compter(adresse)
        raise
    return Response(services.etablissement_public(etab))


def image_logo(quelle: str):
    """Vue Django simple (pas DRF) : renvoie l'image telle quelle, gardée en cache par les navigateurs."""

    def vue(requete, adresse: str):
        if requete.method not in ("GET", "HEAD"):
            return HttpResponse(status=405)
        try:
            trouvee = services.image_logo(adresse, quelle)
        except ErreurMetier:
            trouvee = None
        if not trouvee:
            return HttpResponse("Aucun logo.", status=404, content_type="text/plain; charset=utf-8")
        donnees, type_image = trouvee
        reponse = HttpResponse(donnees, content_type=type_image)
        # L'adresse change à chaque nouveau logo (?v=…) : on peut garder l'image un an.
        reponse["Cache-Control"] = "public, max-age=31536000, immutable"
        reponse["Cross-Origin-Resource-Policy"] = "cross-origin"  # affichée par le site Vercel
        reponse["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return reponse

    return vue


@api_view(["POST"])
def verifier_activation(requete):
    """Page /admin : le responsable colle son code. Valable → adresse de son établissement (code non consommé)."""
    adresse = ip(requete)
    if lim_etablissement_faux_ip.depasse(adresse):
        raise ErreurMetier("Trop de codes incorrects. Réessayez plus tard.", 429)
    d = s.valider(s.CodeActivation, requete.data)
    try:
        etab = services.etablissement_par_activation(d["code"])
    except ErreurMetier:
        lim_etablissement_faux_ip.compter(adresse)
        raise
    return Response(services.etablissement_public(etab))


@api_view(["POST"])
def activer(requete):
    """Création du compte administrateur avec le code d'activation (usage unique)."""
    adresse = ip(requete)
    if lim_etablissement_faux_ip.depasse(adresse):
        raise ErreurMetier("Trop de codes incorrects. Réessayez plus tard.", 429)
    d = s.valider(s.Activation, requete.data)
    try:
        compte = services.activer_etablissement(d["code"], d["identifiant"], d["nom"], d["mot_de_passe"])
    except ErreurMetier as e:
        if e.code == 404:
            lim_etablissement_faux_ip.compter(adresse)
        raise
    jeton = services.creer_session(compte, requete.META.get("HTTP_USER_AGENT", ""), permanente=True)
    return Response({"compte": services.compte_public(compte), "jeton": jeton, "en_attente": False}, status=201)


@api_view(["POST"])
def inscription(requete):
    if not lim_inscription_ip.autoriser(ip(requete)):
        raise ErreurMetier("Trop d'inscriptions depuis cet appareil. Réessayez plus tard.", 429)
    d = s.valider(s.Inscription, requete.data)
    compte = services.inscrire(d["identifiant"], d["nom"], d["mot_de_passe"], d["etablissement"])
    temps_reel.publier(compte.etablissement_id)  # les administrateurs voient la nouvelle demande
    return Response({"compte": services.compte_public(compte), "jeton": None, "en_attente": True}, status=201)


@api_view(["POST"])
def connexion(requete):
    if not lim_connexion_ip.autoriser(ip(requete)):
        raise ErreurMetier("Trop de tentatives depuis cet appareil. Réessayez dans quelques minutes.", 429)
    d = s.valider(s.Connexion, requete.data)
    compte = services.authentifier(d["identifiant"], d["mot_de_passe"], d["etablissement"] or None)
    jeton = services.creer_session(compte, requete.META.get("HTTP_USER_AGENT", ""), permanente=True)
    return Response({"jeton": jeton, "compte": services.compte_public(compte)})


@api_view(["GET"])
@permission_classes([EstSoignant])
def moi(requete):
    return Response(services.compte_public(requete.user))


@api_view(["POST"])
def deconnexion(requete):
    jeton = jeton_de(requete)
    if jeton:
        compte = services.compte_par_jeton(jeton)
        services.supprimer_session(jeton)
        if compte:
            temps_reel.retirer(compte.id)
            if compte.etablissement_id is not None:
                temps_reel.publier(compte.etablissement_id)
    return Response(status=204)


@api_view(["POST"])
@permission_classes([EstSoignant])
def changer_mot_de_passe(requete):
    d = s.valider(s.ChangementMotDePasse, requete.data)
    services.changer_mot_de_passe(requete.user, d["actuel"], d["nouveau"])
    return Response(status=204)


@api_view(["POST", "DELETE"])
@permission_classes([EstSoignant])
def abonnement_push(requete):
    compte = requete.user
    if requete.method == "DELETE":
        d = s.valider(s.SuppressionAbonnementPush, requete.data)
        services.supprimer_abonnement_push(compte.id, d["endpoint"])
        return Response(status=204)
    if not push.disponible():
        raise ErreurMetier("Les notifications push ne sont pas configurées sur le serveur.", 503)
    d = s.valider(s.AbonnementPush, requete.data)
    if not d["endpoint"].startswith("https://"):
        raise ErreurMetier("Adresse d'abonnement push invalide.", 400)
    services.enregistrer_abonnement_push(compte, d["endpoint"], d["keys"]["p256dh"], d["keys"]["auth"])
    abonnement = {**d["keys"], "endpoint": d["endpoint"], "compte_id": compte.id}
    for urgence in services.urgences_actives(compte.id):
        push.envoyer_abonnement(
            abonnement,
            push.donnees_urgence(
                urgence["message_id"], urgence["expediteur_nom"], urgence["expediteur_role"],
                compte.etablissement.vocabulaire,
            ),
        )
    return Response({"ok": True}, status=201)


@api_view(["POST"])
@permission_classes([EstSoignant])
def tester_push(requete):
    """Notification d'essai sur les téléphones de ce compte, avec le résultat (diagnostic)."""
    if not push.disponible():
        raise ErreurMetier("Les notifications push ne sont pas configurées sur le serveur (clés VAPID).", 503)
    resultat = push.tester_compte(requete.user.id, requete.user.etablissement.vocabulaire)
    if not resultat["abonnements"]:
        raise ErreurMetier("Aucun téléphone abonné pour ce compte : activez d'abord la cloche.", 404)
    return Response(resultat)


@api_view(["POST", "DELETE"])
@permission_classes([EstSoignant])
def abonnement_push_mobile(requete):
    compte = requete.user
    d = s.valider(s.JetonPushMobile, requete.data)
    if requete.method == "DELETE":
        services.supprimer_jeton_push_mobile(compte.id, d["token"])
        return Response(status=204)
    services.enregistrer_jeton_push_mobile(compte, d["token"], d["plateforme"])
    return Response({"ok": True, "configure": push_mobile.disponible()}, status=201)


# ==========================================================================
# Soignants : appels
# ==========================================================================
@api_view(["GET"])
@permission_classes([EstSoignant])
def lister_alertes(requete):
    return Response(services.alertes_visibles(_etab(requete)))


@api_view(["POST"])
@permission_classes([EstSoignant])
def accuser_reception(requete, alerte_id: str):
    """Une infirmière accuse réception : l'alarme s'arrête partout."""
    alerte = services.accuser_reception(_etab(requete), alerte_id, requete.user.nom)
    _diffuser(requete)
    push.envoyer_etablissement(_etab(requete).id, push.fin_appel(alerte_id))
    return Response(alerte)


@api_view(["POST"])
@permission_classes([EstSoignant])
def terminer(requete, alerte_id: str):
    alerte = services.terminer(_etab(requete), alerte_id, requete.user.nom)
    _diffuser(requete)
    return Response(alerte)


# ==========================================================================
# Soignants : messagerie
# ==========================================================================
@api_view(["GET", "POST"])
@permission_classes([EstSoignant])
def messages(requete):
    groupe = _groupe_transmission_requete(requete)
    if requete.method == "GET":
        return Response(services.messages(_etab(requete), compte_id=requete.user.id, groupe_id=groupe.id if groupe else None))
    d = s.valider(s.NouveauMessage, requete.data)
    message = services.ajouter_message(_etab(requete), requete.user.nom, d["texte"], requete.user.id, groupe)
    _diffuser_message_equipe(requete, message, groupe)
    return Response(message, status=201)


def _groupe_transmission_requete(requete):
    valeur = requete.query_params.get("groupe", "0")
    if valeur == "0":
        return None
    if not valeur.isdigit() or int(valeur) < 1:
        raise ErreurMetier("Groupe de transmission invalide.", 400)
    return services.verifier_groupe_transmission(requete.user, int(valeur))


def _diffuser_message_equipe(requete, message: dict, groupe=None) -> None:
    if not groupe:
        temps_reel.aux_soignants(requete.user.etablissement_id, {"type": "message", "message": message})
        push.envoyer_etablissement(
            requete.user.etablissement_id,
            push.donnees_message_equipe(message, requete.user.etablissement.slug),
            sauf_compte_id=requete.user.id,
        )
        return
    destinataires = (
        groupe.etablissement.comptes.filter(statut="actif").filter(Q(role="medecin") | Q(role="admin"))
        if groupe.code == "medecins"
        else groupe.etablissement.comptes.filter(statut="actif").filter(
            Q(id__in=groupe.membres.values_list("id", flat=True)) | Q(role="admin")
        )
    )
    donnees_push = push.donnees_message_equipe(message, requete.user.etablissement.slug, groupe.id)
    for compte_id in destinataires.exclude(id=requete.user.id).values_list("id", flat=True):
        temps_reel.a_un_compte(requete.user.etablissement_id, compte_id, {
            "type": "message_groupe", "groupe_id": groupe.id, "message": message,
        })
        push.envoyer_compte(compte_id, donnees_push)


@api_view(["GET", "POST"])
@permission_classes([EstSoignant])
def groupes_transmission(requete):
    if requete.method == "GET":
        return Response(services.groupes_transmission(requete.user))
    if requete.user.role != "admin":
        raise ErreurMetier("Seuls les administrateurs peuvent créer un groupe.", 403)
    nom = requete.data.get("nom")
    membres_ids = requete.data.get("membres", [])
    ajout_tous = requete.data.get("ajout_membres_par_tous", False)
    if not isinstance(nom, str) or not isinstance(membres_ids, list) or any(not isinstance(i, int) or isinstance(i, bool) for i in membres_ids) or not isinstance(ajout_tous, bool):
        raise ErreurMetier("Informations du groupe invalides.", 400)
    groupe = services.creer_groupe_transmission(requete.user, nom, membres_ids, ajout_tous)
    return Response(next(g for g in services.groupes_transmission(requete.user) if g["id"] == groupe.id), status=201)


@api_view(["PATCH", "DELETE"])
@permission_classes([EstSoignant])
def modifier_groupe_transmission(requete, groupe_id: int):
    if requete.user.role != "admin":
        raise ErreurMetier("Seuls les administrateurs peuvent modifier les paramètres du groupe.", 403)
    groupe = services.verifier_groupe_transmission(requete.user, groupe_id)
    if groupe.code:
        raise ErreurMetier("Les paramètres des groupes système ne peuvent pas être modifiés.", 409)
    if requete.method == "DELETE":
        for vocal in groupe.messages.filter(audio__gt="").only("audio"):
            vocal.audio.storage.delete(vocal.audio.name)
        groupe.delete()
        return Response(status=204)
    nom = requete.data.get("nom")
    ajout_tous = requete.data.get("ajout_membres_par_tous")
    if nom is not None and not isinstance(nom, str):
        raise ErreurMetier("Nom de groupe invalide.", 400)
    if ajout_tous is not None and not isinstance(ajout_tous, bool):
        raise ErreurMetier("Paramètre d’ajout des membres invalide.", 400)
    groupe = services.modifier_groupe_transmission(groupe, nom, ajout_tous)
    return Response(next(g for g in services.groupes_transmission(requete.user) if g["id"] == groupe.id))


@api_view(["POST"])
@permission_classes([EstSoignant])
def modifier_membre_groupe_transmission(requete, groupe_id: int):
    groupe = services.verifier_groupe_transmission(requete.user, groupe_id)
    compte_id = requete.data.get("compte_id")
    retirer = requete.data.get("retirer", False)
    if not isinstance(compte_id, int) or isinstance(compte_id, bool) or not isinstance(retirer, bool):
        raise ErreurMetier("Membre à ajouter ou retirer invalide.", 400)
    services.modifier_membre_groupe(groupe, requete.user, compte_id, not retirer)
    return Response(next(g for g in services.groupes_transmission(requete.user) if g["id"] == groupe.id))


@api_view(["POST"])
@permission_classes([EstSoignant])
def supprimer_message_equipe(requete, message_id: int):
    pour_tous = requete.data.get("pour_tous") is True
    message = services.Message.objects.filter(id=message_id, etablissement=requete.user.etablissement).select_related("groupe").first()
    resultat = services.supprimer_message_equipe(message_id, requete.user, pour_tous)
    evenement = {"type": "message_supprime", "conversation": "equipe", "ids": [message_id], "pour_tous": pour_tous,
                 "groupe_id": message.groupe_id if message else None}
    if pour_tous and message and message.groupe_id:
        destinataires = (
            message.groupe.etablissement.comptes.filter(statut="actif").filter(Q(role="medecin") | Q(role="admin"))
            if message.groupe.code == "medecins"
            else message.groupe.etablissement.comptes.filter(statut="actif").filter(
                Q(id__in=message.groupe.membres.values_list("id", flat=True)) | Q(role="admin")
            )
        )
        for compte_id in destinataires.values_list("id", flat=True):
            temps_reel.a_un_compte(requete.user.etablissement_id, compte_id, evenement)
    elif pour_tous:
        temps_reel.aux_soignants(requete.user.etablissement_id, evenement)
    else:
        temps_reel.a_un_compte(requete.user.etablissement_id, requete.user.id, evenement)
    return Response(resultat)


@api_view(["POST"])
@parser_classes([])
@permission_classes([EstSoignant])
def vocal_equipe(requete):
    groupe = _groupe_transmission_requete(requete)
    audio_type = requete.META.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower()
    if audio_type not in TYPES_AUDIO_AUTORISES:
        raise ErreurMetier("Format audio non pris en charge.", 415)
    import tempfile
    from django.core.files import File
    extensions = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "audio/mpeg": "mp3", "audio/wav": "wav"}
    with tempfile.TemporaryFile(mode="w+b") as flux:
        corps = requete._request
        while bloc := corps.read(256 * 1024):
            flux.write(bloc)
        if flux.tell() == 0:
            raise ErreurMetier("L'enregistrement vocal est vide.")
        flux.seek(0)
        message = services.ajouter_vocal_equipe(_etab(requete), requete.user.nom, requete.user.id,
                                                 File(flux, name=f"vocal.{extensions[audio_type]}"), audio_type, groupe)
    _diffuser_message_equipe(requete, message, groupe)
    return Response(message, status=201)


@api_view(["GET"])
@permission_classes([EstSoignant])
def lire_vocal_equipe(requete, message_id: int):
    vocal = services.Message.objects.filter(id=message_id, etablissement=_etab(requete), type="audio").first()
    if not vocal or not vocal.audio:
        raise ErreurMetier("Message vocal introuvable.", 404)
    if vocal.groupe_id:
        services.verifier_groupe_transmission(requete.user, vocal.groupe_id)
    from django.http import FileResponse
    try:
        fichier = vocal.audio.open("rb")
    except (FileNotFoundError, ValueError):
        raise ErreurMetier("Message vocal introuvable.", 404)
    reponse = FileResponse(fichier, content_type=vocal.audio_type or "audio/mp4")
    reponse["Content-Disposition"] = "inline"
    return reponse


@api_view(["POST"])
@permission_classes([EstSoignant])
def confirmer_ecoute_vocal_equipe(requete, message_id: int):
    supprime = services.confirmer_ecoute_vocal_equipe(message_id, requete.user)
    message = services.Message.objects.filter(id=message_id, etablissement=requete.user.etablissement).first()
    if message and message.auteur_compte_id:
        temps_reel.a_un_compte(requete.user.etablissement_id, message.auteur_compte_id, {
            "type": "message_ecoute", "conversation": "equipe", "message_id": message_id,
        })
    return Response({"ok": True, "supprime": supprime})


@api_view(["GET", "POST"])
@permission_classes([EstSoignant])
def messages_prives(requete, autre_id: int):
    compte = requete.user
    services.partenaire_medical(compte, autre_id)
    if requete.method == "GET":
        return Response(services.messages_prives(compte.id, autre_id))
    d = s.valider(s.NouveauMessage, requete.data)
    message = services.ajouter_message_prive(compte.id, autre_id, d["texte"])
    temps_reel.a_un_compte(compte.etablissement_id, autre_id, {"type": "message_prive", "message": message})
    push.envoyer_compte(autre_id, push.donnees_message_prive(message, compte.etablissement.slug))
    return Response(message, status=201)


@api_view(["POST"])
@permission_classes([EstSoignant])
def supprimer_message_prive(requete, message_id: int):
    pour_tous = requete.data.get("pour_tous") is True
    resultat = services.supprimer_message_prive(message_id, requete.user, pour_tous)
    evenement = {
        "type": "message_supprime",
        "conversation": "prive",
        "ids": [message_id],
        "autre_id": resultat["autre_id"],
        "pour_tous": pour_tous,
    }
    destinataires = {requete.user.id}
    if pour_tous:
        destinataires.add(resultat["autre_id"])
    for compte_id in destinataires:
        temps_reel.a_un_compte(requete.user.etablissement_id, compte_id, evenement)
    return Response(resultat)


@api_view(["POST"])
@permission_classes([EstSoignant])
def marquer_messages_prives_lus(requete, autre_id: int):
    compte = requete.user
    services.partenaire_medical(compte, autre_id)
    lecture = services.marquer_messages_prives_lus(compte.id, autre_id)
    if lecture["ids"]:
        temps_reel.a_un_compte(compte.etablissement_id, autre_id, {"type": "messages_prives_lus", **lecture})
    return Response(lecture)


@api_view(["POST"])
@permission_classes([EstSoignant])
def urgence_privee(requete, destinataire_id: int):
    compte = requete.user
    destinataire = services.partenaire_medical(compte, destinataire_id)
    if not temps_reel.compte_en_ligne(destinataire):
        return Response(services.ajouter_appel_manque(compte.id, destinataire_id), status=201)
    message = services.ajouter_message_prive(compte.id, destinataire_id, "🚨 URGENCE — Vous êtes demandé(e).")
    services.ajouter_urgence(message["id"], destinataire_id)  # sonne jusqu'au « J'arrive »
    etab_id = compte.etablissement_id
    temps_reel.a_un_compte(etab_id, destinataire_id, {"type": "message_prive", "message": message, "urgence": True})
    urgence = next(u for u in services.urgences_actives(destinataire_id) if u["message_id"] == message["id"])
    temps_reel.a_un_compte(etab_id, destinataire_id, {"type": "urgence_debut", "urgence": urgence})
    push.envoyer_compte(
        destinataire_id,
        push.donnees_urgence(
            message["id"],
            compte.nom,
            compte.role,
            compte.id,
            compte.etablissement.slug,
            compte.etablissement.vocabulaire,
        ),
    )
    return Response(message, status=201)


@api_view(["POST"])
@parser_classes([])
@permission_classes([EstSoignant])
def vocal_prive(requete, destinataire_id: int):
    compte = requete.user
    services.partenaire_medical(compte, destinataire_id)
    audio_type = requete.META.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower()
    if audio_type not in TYPES_AUDIO_AUTORISES:
        raise ErreurMetier("Format audio non pris en charge par ce navigateur.", 415)
    import tempfile
    from django.core.files import File

    with tempfile.TemporaryFile(mode="w+b") as flux:
        corps = requete._request
        while bloc := corps.read(256 * 1024):
            flux.write(bloc)
        if flux.tell() == 0:
            raise ErreurMetier("L'enregistrement vocal est vide.")
        flux.seek(0)
        extension = {
            "audio/webm": "webm",
            "audio/ogg": "ogg",
            "audio/mp4": "m4a",
            "audio/mpeg": "mp3",
            "audio/wav": "wav",
        }[audio_type]
        message = services.ajouter_vocal_prive(
            compte.id, destinataire_id, File(flux, name=f"vocal.{extension}"), audio_type
        )
    temps_reel.a_un_compte(compte.etablissement_id, destinataire_id, {"type": "message_prive", "message": message})
    push.envoyer_compte(destinataire_id, push.donnees_message_prive(message, compte.etablissement.slug))
    return Response(message, status=201)


@api_view(["POST"])
@permission_classes([EstSoignant])
def jarrive(requete, message_id: int):
    """« J'arrive » : clôt une urgence privée. Seul son destinataire peut le faire."""
    compte = requete.user
    urgence = services.urgence_par_message(message_id)
    if not urgence or not urgence.actif:
        raise ErreurMetier("Aucune urgence active pour ce message.", 400)
    if urgence.destinataire_id != compte.id:
        raise ErreurMetier("Vous n'êtes pas le destinataire de cette urgence.", 403)
    demandeur_id = urgence.message.expediteur_id
    confirmation = services.ajouter_message_prive(
        compte.id,
        demandeur_id,
        f"{compte.nom} arrive et prend votre urgence en charge.",
    )
    fermeture = services.clore_urgence(message_id, compte.nom)
    temps_reel.a_un_compte(
        compte.etablissement_id,
        demandeur_id,
        {"type": "message_prive", "message": confirmation},
    )
    push.envoyer_compte(
        demandeur_id,
        push.donnees_message_prive(confirmation, compte.etablissement.slug),
    )
    temps_reel.a_un_compte(
        compte.etablissement_id, compte.id, {"type": "urgence_terminee", "message_id": message_id, "par": compte.nom}
    )
    push.envoyer_compte(compte.id, {"type": "urgence_terminee", "tag": f"urgence-privee-{message_id}"})
    _diffuser(requete)
    return Response({"ok": True, "fermeture": fermeture})


@api_view(["GET"])
@permission_classes([EstSoignant])
def lire_vocal(requete, autre_id: int, message_id: int):
    compte = requete.user
    services.partenaire_medical(compte, autre_id)
    vocal = services.vocal_prive(message_id, compte.id, autre_id)
    if not vocal or not vocal.audio:
        raise ErreurMetier("Message vocal introuvable.", 404)
    from django.http import FileResponse
    try:
        fichier = vocal.audio.open("rb")
    except (FileNotFoundError, ValueError):
        raise ErreurMetier("Message vocal introuvable.", 404)
    reponse = FileResponse(fichier, content_type=vocal.audio_type)
    reponse["Content-Disposition"] = "inline"
    return reponse


@api_view(["POST"])
@permission_classes([EstSoignant])
def confirmer_ecoute_vocal(requete, autre_id: int, message_id: int):
    services.partenaire_medical(requete.user, autre_id)
    services.supprimer_vocal_apres_ecoute(message_id, requete.user.id, autre_id)
    temps_reel.a_un_compte(requete.user.etablissement_id, autre_id, {
        "type": "message_ecoute", "conversation": "prive", "message_id": message_id,
    })
    return Response({"ok": True})


# ==========================================================================
# Soignants : patients et lits
# ==========================================================================
@api_view(["POST"])
@permission_classes([EstSoignant])
def admission(requete, chambre_id: str, lit: int):
    """Admettre un patient sur un lit : renvoie le code de séjour à lui donner."""
    d = s.valider(s.Admission, requete.data)
    sejour = services.admettre(_etab(requete), chambre_id, lit, d["initiales"], requete.user.nom, d["sortie_prevue"])
    _diffuser(requete)
    return Response(sejour, status=201)


@api_view(["POST"])
@permission_classes([EstSoignant])
def changer_code_sejour(requete, chambre_id: str, lit: int):
    sejour = services.changer_code_sejour(_etab(requete), chambre_id, lit)
    _diffuser(requete)
    return Response(sejour)


@api_view(["POST"])
@permission_classes([EstSoignant])
def modifier_sortie_prevue(requete, chambre_id: str, lit: int):
    """Prolonger ou avancer la sortie automatique (ou la retirer)."""
    d = s.valider(s.SortiePrevue, requete.data)
    sejour = services.modifier_sortie_prevue(_etab(requete), chambre_id, lit, d["sortie_prevue"])
    _diffuser(requete)
    return Response(sejour)


@api_view(["POST"])
@permission_classes([EstSoignant])
def sortie(requete, chambre_id: str, lit: int):
    """Sortie du patient de ce lit : son téléphone ne peut plus appeler."""
    sejour = services.sortie(_etab(requete), chambre_id, lit, requete.user.nom)
    _diffuser(requete)
    return Response(sejour)


# ==========================================================================
# Administration (dans l'établissement de l'administrateur)
# ==========================================================================
@api_view(["GET", "POST"])
@permission_classes([EstAdministrateur])
def admin_etablissement(requete):
    """Nom, adresse et type de l'établissement (l'adresse sert au personnel pour demander un compte)."""
    etab = _etab(requete)
    if requete.method == "GET":
        return Response(services.etablissement_public(etab))
    d = s.valider(s.NomEtablissement, requete.data)
    return Response(services.renommer_etablissement(etab, d["nom"]))


@api_view(["GET", "POST"])
@permission_classes([EstAdministrateur])
def admin_code_acces_etablissement(requete):
    """Code partageable pour associer les applications mobiles à l'établissement."""
    etab = _etab(requete)
    code = services.code_acces_etablissement(etab, renouveler=requete.method == "POST")
    return Response({"code": code, "nom": etab.nom})


@api_view(["PUT", "DELETE"])
@permission_classes([EstAdministrateur])
def admin_logo(requete):
    """Logo de l'établissement : affiché dans toutes ses pages, ses affiches et son application installée."""
    etab = _etab(requete)
    if requete.method == "DELETE":
        resultat = services.retirer_logo(etab)
    else:
        d = s.valider(s.Logo, requete.data)
        resultat = services.changer_logo(
            etab, _base64(d["image"]), _base64(d["icone"]), _base64(d["icone_masquable"])
        )
    _diffuser(requete)
    return Response(resultat)


def _base64(texte: str) -> bytes:
    """Accepte « data:image/png;base64,… » ou le base64 seul."""
    import base64
    import binascii

    if texte.startswith("data:"):
        texte = texte.partition(",")[2]
    try:
        return base64.b64decode(texte, validate=True)
    except (binascii.Error, ValueError):
        raise ErreurMetier("Image illisible.")


@api_view(["GET"])
@permission_classes([EstAdministrateur])
def admin_comptes(requete):
    return Response(services.lister_comptes(_etab(requete)))


@api_view(["GET", "POST"])
@permission_classes([EstAdministrateur])
def admin_roles(requete):
    if requete.method == "GET":
        return Response(services.lister_roles_personnalises(_etab(requete)))
    d = s.valider(s.NouveauRolePersonnalise, requete.data)
    role = services.creer_role_personnalise(_etab(requete), d["nom"], d.get("niveau_acces", "infirmier"))
    _diffuser(requete)
    return Response(role, status=201)


@api_view(["PATCH", "DELETE"])
@permission_classes([EstAdministrateur])
def admin_role_personnalise(requete, role_id: int):
    etab = _etab(requete)
    if requete.method == "DELETE":
        comptes_reattribues = services.supprimer_role_personnalise(etab, role_id)
        for compte_id in comptes_reattribues:
            temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)
        _diffuser(requete)
        return Response(status=204)
    d = s.valider(s.NouveauRolePersonnalise, requete.data)
    comptes = []
    if "niveau_acces" in d:
        comptes = list(etab.comptes.filter(role_personnalise_id=role_id).values_list("id", flat=True))
    role = services.modifier_role_personnalise(etab, role_id, d["nom"], d.get("niveau_acces"))
    for compte_id in comptes:
        temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)
    _diffuser(requete)
    return Response(role)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_statut(requete, compte_id: int):
    d = s.valider(s.NouveauStatut, requete.data)
    compte = services.changer_statut(_etab(requete), compte_id, d["statut"], requete.user)
    if compte["statut"] != "actif":
        temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)
    _diffuser(requete)
    return Response(compte)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_role(requete, compte_id: int):
    d = s.valider(s.NouveauRole, requete.data)
    compte = services.changer_role(_etab(requete), compte_id, d["role"], requete.user)
    temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)  # se reconnecte avec ses nouveaux droits
    _diffuser(requete)
    return Response(compte)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_reinitialiser(requete, compte_id: int):
    provisoire = services.reinitialiser_mot_de_passe(_etab(requete), compte_id)
    temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)
    _diffuser(requete)
    return Response({"mot_de_passe": provisoire})


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_deconnecter(requete, compte_id: int):
    services._exiger_compte(_etab(requete), compte_id)
    services.supprimer_sessions_compte(compte_id)
    temps_reel.fermer_compte(requete.user.etablissement_id, compte_id)
    _diffuser(requete)
    return Response(status=204)


@api_view(["DELETE"])
@permission_classes([EstAdministrateur])
def admin_supprimer_compte(requete, compte_id: int):
    services.supprimer_compte(_etab(requete), compte_id, requete.user)
    temps_reel.fermer_compte(requete.user.etablissement_id, compte_id, journaliser=False)
    _diffuser(requete)
    return Response(status=204)


@api_view(["GET", "POST"])
@permission_classes([EstAdministrateur])
def admin_chambres(requete):
    if requete.method == "GET":
        return Response(services.lister_chambres(_etab(requete), avec_codes=True))
    d = s.valider(s.NouvelleChambre, requete.data)
    chambre = services.ajouter_chambre(_etab(requete), d["id"], d["libelle"], d["service"], d["lits"])
    _diffuser(requete)
    return Response(chambre, status=201)


@api_view(["GET", "POST", "PATCH", "DELETE"])
@permission_classes([EstAdministrateur])
def admin_services(requete, service_id: int | None = None):
    etab = _etab(requete)
    if requete.method == "PATCH":
        d = s.valider(s.NouveauService, requete.data)
        service = services.modifier_service(etab, service_id, d["nom"])
        _diffuser(requete)
        return Response(service)
    if requete.method == "DELETE":
        services.supprimer_service(etab, service_id)
        _diffuser(requete)
        return Response(status=204)
    if requete.method == "GET":
        return Response(services.lister_services(etab))
    d = s.valider(s.NouveauService, requete.data)
    service = services.ajouter_service(etab, d["nom"])
    _diffuser(requete)
    return Response(service, status=201)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_changer_lits(requete, chambre_id: str):
    d = s.valider(s.NombreLits, requete.data)
    chambre = services.changer_lits(_etab(requete), chambre_id, d["lits"])
    _diffuser(requete)
    return Response(chambre)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_changer_service_chambre(requete, chambre_id: str):
    d = s.valider(s.ServiceLieu, requete.data)
    chambre = services.changer_service_chambre(_etab(requete), chambre_id, d["service"])
    _diffuser(requete)
    return Response(chambre)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_changer_libelle_chambre(requete, chambre_id: str):
    d = s.valider(s.LibelleLieu, requete.data)
    chambre = services.changer_libelle_chambre(_etab(requete), chambre_id, d["libelle"])
    _diffuser(requete)
    return Response(chambre)


@api_view(["DELETE"])
@permission_classes([EstAdministrateur])
def admin_supprimer_chambre(requete, chambre_id: str):
    services.supprimer_chambre(_etab(requete), chambre_id)
    temps_reel.fermer_bornes(requete.user.etablissement_id, chambre_id)
    _diffuser(requete)
    return Response(status=204)


@api_view(["POST"])
@permission_classes([EstAdministrateur])
def admin_regenerer_code(requete, chambre_id: str):
    chambre = services.regenerer_code(_etab(requete), chambre_id)
    temps_reel.fermer_bornes(requete.user.etablissement_id, chambre_id)
    return Response(chambre)


# ==========================================================================
# Bornes patient (publiques, protégées par le code de la chambre)
# ==========================================================================
def _borne(jeton: str, requete):
    """Chambre correspondant au lien imprimé sur la porte (ex. « 104-K7QM »)."""
    adresse = ip(requete)
    if lim_code_faux_ip.depasse(adresse):
        raise ErreurMetier("Trop de tentatives. Réessayez plus tard.", 429)
    chambre = services.chambre_par_jeton(jeton)
    if not chambre:
        lim_code_faux_ip.compter(adresse)
        raise ErreurMetier("Code de chambre invalide. Scannez de nouveau le code sur la porte.", 404)
    return chambre


def _jeton_sejour(requete) -> str | None:
    return requete.META.get("HTTP_X_SEJOUR") or None


def _exiger_sejour_actif(chambre, requete):
    statut, sejour = services.appareil(chambre, _jeton_sejour(requete))
    if statut != "actif":
        raise ErreurMetier(message_statut(statut, chambre.etablissement.vocabulaire), 403)
    return sejour


@api_view(["GET"])
def lire_borne(requete, jeton: str):
    chambre = _borne(jeton, requete)
    statut, sejour = services.appareil(chambre, _jeton_sejour(requete))
    return Response(
        {
            "chambre": services.chambre_dict(chambre),
            "etablissement": services.etablissement_public(chambre.etablissement),
            "statut": statut,
            "lit": sejour.lit if sejour else None,
            "alerte": services.alerte_active_sejour(sejour.id) if sejour else None,
        }
    )


@api_view(["POST"])
def activer_telephone(requete, jeton: str):
    """Le patient saisit le code de séjour une fois : son téléphone peut ensuite appeler."""
    chambre = _borne(jeton, requete)
    adresse = ip(requete)
    if lim_sejour_faux_ip.depasse(adresse):
        raise ErreurMetier("Trop d'essais. Réessayez dans quelques minutes ou demandez l'aide d'une infirmière.", 429)
    d = s.valider(s.CodeSejour, requete.data)
    try:
        jeton_tel = services.activer_appareil(chambre, d["code"])
    except ErreurMetier as e:
        if e.code == 401:
            lim_sejour_faux_ip.compter(adresse)
        raise
    return Response({"jeton_sejour": jeton_tel})


@api_view(["POST"])
def appeler(requete, jeton: str):
    """Le patient appuie sur le bouton."""
    chambre = _borne(jeton, requete)
    sejour = _exiger_sejour_actif(chambre, requete)
    existante = services.alerte_active_sejour(sejour.id)
    if existante:
        return Response(existante)
    if not lim_appel_lit.autoriser(sejour.id) or not lim_appel_ip.autoriser(ip(requete)):
        conseil = chambre.etablissement.vocabulaire["conseil_urgence"]
        raise ErreurMetier(f"Trop d'appels en peu de temps. {conseil}", 429)
    alerte, nouvelle = services.creer_alerte(sejour)
    temps_reel.publier(chambre.etablissement_id)
    if nouvelle:
        # Téléphones du personnel, même application fermée ou écran éteint.
        etab = chambre.etablissement
        push.envoyer_etablissement(etab.id, push.donnees_appel(alerte, etab.slug, etab.vocabulaire))
    return Response(alerte)


@api_view(["POST"])
def annuler(requete, jeton: str):
    """Le patient annule son appel."""
    chambre = _borne(jeton, requete)
    sejour = _exiger_sejour_actif(chambre, requete)
    alerte = services.annuler_sejour(sejour.id)
    v = chambre.etablissement.vocabulaire
    if alerte:
        temps_reel.publier(chambre.etablissement_id)
        push.envoyer_etablissement(chambre.etablissement_id, push.fin_appel(alerte["id"]))
        temps_reel.aux_soignants(
            chambre.etablissement_id,
            {
                "type": "info",
                "texte": f"{alerte['chambre_libelle']}, {v['place'].lower()} {alerte['lit']} : "
                f"appel annulé par le {v['beneficiaire'].lower()}.",
            },
        )
    return Response({"ok": True})


# ==========================================================================
# Temps réel par AJAX (mêmes messages que les WebSockets)
# ==========================================================================
@api_view(["GET"])
def sondage_soignant(requete):
    compte = requete.user or services.compte_par_jeton(requete.query_params.get("jeton"))
    if not compte:
        raise ErreurMetier("Session expirée. Reconnectez-vous.", 401)
    temps_reel.verifier_sorties_si_necessaire()
    if temps_reel.marquer_present(compte):
        temps_reel.publier(compte.etablissement_id)  # collègues en WebSocket : liste « équipe » à jour
    curseur = requete.query_params.get("curseur")
    if curseur is None or not curseur.isdigit():
        # Première requête : mêmes messages qu'à l'ouverture du WebSocket.
        nouveau = temps_reel.dernier_id()
        evenements = temps_reel.messages_ouverture(compte)
    else:
        evenements, nouveau = temps_reel.evenements_depuis(int(curseur), compte)
    evenements.append(temps_reel.etat_soignants(compte))
    return Response({"curseur": nouveau, "evenements": evenements})


@api_view(["GET"])
def presence_mobile(requete):
    """Heartbeat léger pour maintenir la présence mobile en arrière-plan."""
    compte = requete.user
    if not getattr(compte, "etablissement_id", None):
        compte = services.compte_par_jeton(jeton_de(requete))
    if not compte:
        raise ErreurMetier("Session expirée. Reconnectez-vous.", 401)
    temps_reel.verifier_sorties_si_necessaire()
    if temps_reel.marquer_present(compte):
        temps_reel.publier(compte.etablissement_id)
    return Response(status=204)


@api_view(["GET"])
def sondage_borne(requete, jeton: str):
    chambre = _borne(jeton, requete)  # 404 si le code de chambre n'est plus valide
    temps_reel.verifier_sorties_si_necessaire()
    sejour = _jeton_sejour(requete) or requete.query_params.get("sejour") or None
    return Response({"curseur": None, "evenements": [temps_reel.etat_borne(chambre, sejour)]})
