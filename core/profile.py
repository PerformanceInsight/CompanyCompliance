"""My Profile: each user changes their own name, surname, email and photo (from their name in the menu)."""
from io import BytesIO

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render

from accounts.models import User

PHOTO_SIZE = 256          # stored as a square JPEG of this many pixels
MAX_UPLOAD = 10 * 1024 * 1024


def square_jpeg(upload):
    """Turn an uploaded picture the right way up, crop it to a centred square and shrink it."""
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(Image.open(upload))
    if img.mode not in ("RGB", "L"):
        background = Image.new("RGB", img.size, "white")
        background.paste(img, mask=img.convert("RGBA").split()[-1])
        img = background
    img = ImageOps.fit(img.convert("RGB"), (PHOTO_SIZE, PHOTO_SIZE), Image.LANCZOS)
    out = BytesIO()
    img.save(out, "JPEG", quality=88)
    return ContentFile(out.getvalue())


def check_photo(upload):
    """Raise a clear ValidationError when an upload is too big or not a picture Pillow can read."""
    from PIL import Image, UnidentifiedImageError

    if upload.size > MAX_UPLOAD:
        raise forms.ValidationError("The photo is too large (10 MB at most).")
    try:
        Image.open(upload).verify()
    except (UnidentifiedImageError, OSError, ValueError):
        raise forms.ValidationError("This picture could not be read. Try a JPEG or PNG.")
    finally:
        upload.seek(0)


def change_photo(user, upload=None, remove=False):
    """Give a login a new photo (cropped to a square) or remove it, save the login, and delete the old file.
    Used by My Profile and by Setup → Users."""
    old = user.photo.name if user.photo else ""
    if upload:
        check_photo(upload)
        try:
            content = square_jpeg(upload)
        except Exception:  # noqa: BLE001 - Pillow could not read it after all
            raise forms.ValidationError("This picture could not be read. Try a JPEG or PNG.")
        if user.pk is None:
            user.save()          # the file name uses the login's id
        user.photo.save("photo.jpg", content, save=False)
    elif remove:
        user.photo = ""
    user.save()
    if old and old != (user.photo.name if user.photo else ""):
        user.photo.storage.delete(old)


def avatar_html(person, size):
    """The round photo (or initials) with inline styles, for Setup screens that don't load the app's CSS."""
    from django.utils.html import format_html

    common = (f"width:{size}px;height:{size}px;border-radius:50%;display:inline-flex;align-items:center;"
              f"justify-content:center;vertical-align:middle;flex-shrink:0")
    if person.photo:
        return format_html('<img src="{}" alt="" width="{}" height="{}" style="{};object-fit:cover">',
                           person.photo_url, size, size, common)
    return format_html('<span aria-hidden="true" style="{};background:#1f5f8b;color:#fff;font-weight:600;'
                       'font-size:{}px">{}</span>', common, max(10, size * 2 // 5), person.initials)


class ProfileForm(forms.ModelForm):
    photo = forms.ImageField(required=False, label="New photo",
                             help_text="A photo of your face works best; it is cropped to a circle.",
                             widget=forms.FileInput(attrs={"accept": "image/*"}))
    remove_photo = forms.BooleanField(required=False, label="Remove photo")

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email"]
        labels = {"first_name": "Name", "last_name": "Surname", "email": "Email"}
        help_texts = {"email": "Invitations, approvals and reminders are sent here."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("first_name", "last_name", "email"):
            self.fields[name].required = True

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo:
            check_photo(photo)
        return photo

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another user already has this email address.")
        return email


@login_required
def profile(request):
    user = request.user
    form = ProfileForm(request.POST or None, request.FILES or None, instance=user)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        try:
            change_photo(user, form.cleaned_data.get("photo"), form.cleaned_data.get("remove_photo"))
        except forms.ValidationError as e:
            form.add_error("photo", e)
            return render(request, "core/profile.html", {"form": form})
        messages.success(request, "Your profile is saved.")
        return redirect("profile")
    return render(request, "core/profile.html", {"form": form})


@login_required
def photo(request, pk):
    """A user's photo, for signed-in users only (photos are not public files)."""
    owner = get_object_or_404(User, pk=pk)
    if not owner.photo:
        raise Http404
    try:
        resp = FileResponse(owner.photo.open("rb"), content_type="image/jpeg")
    except FileNotFoundError:
        raise Http404
    resp["Cache-Control"] = "private, max-age=86400"   # the file name changes with every new photo
    return resp
