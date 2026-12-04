from typing import ClassVar

from django import forms

from listings.contact_text import contact_error

from .models import Booking, GuestHouse


class GuestHouseForm(forms.ModelForm):
    class Meta:
        model = GuestHouse
        fields = (
            "name",
            "description",
            "price_per_night",
            "max_guests",
            "min_nights",

            "suburb",
            "town",
            "city",
            "province",

            "location",
            "full_address",
            "postal_code",

            "check_in_time",
            "check_out_time",
            "house_rules",

            "has_wifi",
            "has_parking",
            "has_breakfast",
            "has_pool",
            "has_aircon",
            "has_tv",

            "contact_phone",
            "contact_whatsapp",
            "contact_email",

            "is_active",
        )

        widgets: ClassVar[dict] = {
            "name": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Mama Thandi's Guest House"
            }),

            "description": forms.Textarea(attrs={
                "class": "input",
                "rows": 5,
                "placeholder": "Tell guests what makes your place worth staying at"
            }),

            "price_per_night": forms.NumberInput(attrs={
                "class": "input",
                "placeholder": "e.g. 450"
            }),

            "max_guests": forms.NumberInput(attrs={
                "class": "input",
            }),

            "min_nights": forms.NumberInput(attrs={
                "class": "input",
            }),

            "suburb": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Block H"
            }),

            "town": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Soshanguve"
            }),

            "city": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Pretoria"
            }),

            "province": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Gauteng"
            }),

            "location": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. Soshanguve, Pretoria (what guests will see)"
            }),

            "full_address": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "Street address for verification"
            }),

            "postal_code": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "e.g. 0152",
                "inputmode": "numeric",
            }),

            "check_in_time": forms.TimeInput(attrs={
                "class": "input",
                "type": "time",
            }),

            "check_out_time": forms.TimeInput(attrs={
                "class": "input",
                "type": "time",
            }),

            "house_rules": forms.Textarea(attrs={
                "class": "input",
                "rows": 3,
                "placeholder": "e.g. No smoking indoors, quiet after 22:00"
            }),

            "contact_phone": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "071 234 5678"
            }),

            "contact_whatsapp": forms.TextInput(attrs={
                "class": "input",
                "placeholder": "071 234 5678"
            }),

            "contact_email": forms.EmailInput(attrs={
                "class": "input",
                "placeholder": "you@example.com"
            }),
        }

    def clean_max_guests(self):
        value = self.cleaned_data["max_guests"]
        if value < 1:
            raise forms.ValidationError("Your place must sleep at least 1 guest.")
        return value

    # Guests contact the host with the listing's buttons, never a number
    # typed into the text (see listings.contact_text).
    def _no_contact_details(self, name):
        value = self.cleaned_data.get(name) or ""
        error = contact_error(value)
        if error:
            raise forms.ValidationError(error)
        return value

    def clean_name(self):
        return self._no_contact_details("name")

    def clean_description(self):
        return self._no_contact_details("description")

    def clean_house_rules(self):
        return self._no_contact_details("house_rules")


class BookingForm(forms.ModelForm):
    class Meta:
        model = Booking
        fields = ("check_in", "check_out", "num_guests", "message")

        widgets: ClassVar[dict] = {
            "check_in": forms.DateInput(attrs={
                "class": "input",
                "type": "date",
            }),
            "check_out": forms.DateInput(attrs={
                "class": "input",
                "type": "date",
            }),
            "num_guests": forms.NumberInput(attrs={
                "class": "input",
            }),
            "message": forms.Textarea(attrs={
                "class": "input",
                "rows": 3,
                "placeholder": "Optional. Anything the host should know, such as your arrival time or how many children are coming."
            }),
        }

    def __init__(self, *args, guesthouse=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.guesthouse = guesthouse
        # These show as messages on the guest house page, away from the
        # fields, so each one names its field.
        self.fields["check_in"].error_messages["required"] = "Please choose a check-in date."
        self.fields["check_out"].error_messages["required"] = "Please choose a check-out date."
        self.fields["num_guests"].error_messages["required"] = "Please enter the number of guests."

    def clean(self):
        cleaned = super().clean()
        check_in = cleaned.get("check_in")
        check_out = cleaned.get("check_out")
        num_guests = cleaned.get("num_guests")

        if check_in and check_out and check_out <= check_in:
            self.add_error("check_out", "Check-out must be after check-in.")

        if check_in and check_out and self.guesthouse:
            nights = (check_out - check_in).days
            # Only once the dates are in order: dates the wrong way round
            # already have their own error above.
            min_nights = self.guesthouse.min_nights
            if 0 < nights < min_nights:
                self.add_error(
                    "check_out",
                    f"This place has a minimum stay of {min_nights} night{'s' if min_nights != 1 else ''}."
                )

        if num_guests and self.guesthouse and num_guests > self.guesthouse.max_guests:
            self.add_error(
                "num_guests",
                f"This place sleeps a maximum of {self.guesthouse.max_guests} guests."
            )

        return cleaned