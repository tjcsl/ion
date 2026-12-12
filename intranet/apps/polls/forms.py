from django import forms

from ...utils.html import safe_html_with_inline_images
from .models import Poll


class PollForm(forms.ModelForm):
    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request

    def clean_description(self):
        desc = self.cleaned_data["description"]
        # SAFE HTML
        desc = safe_html_with_inline_images(desc, request=self.request)
        return desc

    class Meta:
        model = Poll
        fields = ["title", "description", "start_time", "end_time", "visible", "is_secret", "is_election", "is_randomized", "groups"]
        widgets = {"description": forms.Textarea()}
        labels = {"is_secret": "Secret", "is_election": "Election", "is_randomized": "Randomized"}
        help_texts = {
            "is_secret": "This will prevent Ion administrators from viewing individual users' votes.",
            "is_election": "Enable election formatting and results features.",
            "is_randomized": "Enable randomizing the order of choices.",
        }
