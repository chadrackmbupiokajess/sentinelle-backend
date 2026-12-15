"""/admin/ (sur l'adresse du backend) : admin Django (cas avancés). Au quotidien, utilisez la page /plateforme du site."""

from django.contrib import admin
from django.db.models import Count
from django.utils import timezone

from .models import Chambre, Compte, EcouteVocalEquipe, Etablissement, Message, MessagePrive, TypeEtablissement


@admin.register(TypeEtablissement)
class TypeEtablissementAdmin(admin.ModelAdmin):
    list_display = ("nom", "cree_le")


class ChambreEnLigne(admin.TabularInline):
    model = Chambre
    fields = ("numero", "libelle", "service", "lits", "code")
    readonly_fields = ("code",)
    extra = 0


@admin.register(Etablissement)
class EtablissementAdmin(admin.ModelAdmin):
    list_display = ("nom", "type", "slug", "actif", "nb_comptes", "nb_chambres", "cree_le")
    list_filter = ("actif", "type")
    search_fields = ("nom", "slug")
    readonly_fields = ("slug", "code_activation", "code_activation_expire", "active_le", "cree_le", "a_logo", "logo_version")
    inlines = [ChambreEnLigne]

    def get_queryset(self, requete):
        return super().get_queryset(requete).annotate(
            _comptes=Count("comptes", distinct=True), _chambres=Count("chambres", distinct=True)
        )

    @admin.display(description="comptes", ordering="_comptes")
    def nb_comptes(self, obj):
        return obj._comptes

    @admin.display(description="chambres", ordering="_chambres")
    def nb_chambres(self, obj):
        return obj._chambres

    def has_add_permission(self, requete):
        return False  # création depuis /plateforme (adresse, code d'activation, lieux de départ)


@admin.register(Compte)
class CompteAdmin(admin.ModelAdmin):
    list_display = ("nom", "identifiant", "etablissement", "role", "statut", "cree_le")
    list_filter = ("role", "statut", "etablissement")
    search_fields = ("nom", "identifiant")
    fields = ("etablissement", "identifiant", "nom", "role", "statut", "doit_changer", "is_staff", "is_superuser", "cree_le")
    readonly_fields = ("cree_le",)


@admin.register(Message)
class MessageEquipeAdmin(admin.ModelAdmin):
    list_display = ("id", "cree_le", "etablissement", "auteur", "type", "suivi_ecoutes", "vocal_expire_le", "etat_vocal")
    list_filter = ("type", "cree_le", "vocal_expire_le", "etablissement")
    search_fields = ("auteur", "texte", "etablissement__nom")
    fields = (
        "etablissement", "auteur", "auteur_compte", "type", "texte", "cree_le", "vocal_expire_le",
        "nom_fichier_vocal", "audio_type", "suivi_ecoutes", "etat_vocal",
    )
    readonly_fields = fields

    @admin.display(description="Écoutes terminées")
    def suivi_ecoutes(self, message):
        suivis = EcouteVocalEquipe.objects.filter(message=message, compte__statut="actif")
        return f"{suivis.filter(ecoute_le__isnull=False).count()}/{suivis.count()}"

    @admin.display(description="Fichier vocal")
    def nom_fichier_vocal(self, message):
        return message.audio.name if message.audio and message.audio.name else "Aucun fichier"

    @admin.display(description="État du stockage")
    def etat_vocal(self, message):
        if message.type != "audio":
            return "—"
        if not message.audio or not message.audio.name:
            return "Supprimé après écoute par l’équipe"
        if message.vocal_expire_le and message.vocal_expire_le <= timezone.now():
            return "Échu — en attente de la tâche de nettoyage"
        try:
            return "Présent dans le stockage privé" if message.audio.storage.exists(message.audio.name) else "Absent du stockage (référence en base)"
        except Exception:
            return "Vérification du stockage impossible"

    def has_add_permission(self, requete):
        return False


@admin.register(MessagePrive)
class MessagePriveAdmin(admin.ModelAdmin):
    list_display = ("id", "cree_le", "expediteur", "destinataire", "type", "lu_le", "etat_vocal")
    list_filter = ("type", "cree_le")
    search_fields = ("expediteur__nom", "destinataire__nom", "texte")
    fields = (
        "expediteur", "destinataire", "type", "texte", "cree_le", "lu_le",
        "nom_fichier_vocal", "audio_type", "etat_vocal",
    )
    readonly_fields = fields

    @admin.display(description="Fichier vocal (stockage privé)")
    def nom_fichier_vocal(self, message):
        if message.type != "audio":
            return "—"
        if not message.audio or not message.audio.name:
            return "Aucun fichier"
        return message.audio.name

    @admin.display(description="Fichier vocal sur le serveur")
    def etat_vocal(self, message):
        if message.type != "audio":
            return "—"
        if not message.audio or not message.audio.name:
            return "Supprimé après écoute"
        try:
            return "Présent dans le stockage privé" if message.audio.storage.exists(message.audio.name) else "Absent du stockage (référence en base)"
        except Exception:
            return "Vérification du stockage impossible"

    def has_add_permission(self, requete):
        return False
