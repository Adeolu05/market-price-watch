import io
import shutil
import tempfile
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import ProtectedError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .forms import PriceReportForm
from .models import Item, Market, PriceReport

# Uploaded test photos go to a temporary folder, never the real media folder.
TEST_MEDIA_ROOT = tempfile.mkdtemp()


def make_image(name="tag.png", size=(10, 10)):
    """Return a small, real PNG image as an uploaded file."""
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


# Tests use plain HTTP, so the production HTTPS redirect is switched off here.
@override_settings(SECURE_SSL_REDIRECT=False)
class PriceWatchTestCase(TestCase):
    """Shared sample data: one item sold at two markets."""

    @classmethod
    def setUpTestData(cls):
        cls.bodija = Market.objects.create(name="Bodija Market", city="Ibadan", state="Oyo")
        cls.mile12 = Market.objects.create(name="Mile 12 Market", city="Lagos", state="Lagos")
        cls.rice = Item.objects.create(name="Rice", unit="50kg bag", category=Item.Category.GRAINS)


class ModelTests(PriceWatchTestCase):
    def test_string_representations(self):
        report = PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal("85000"))
        report.refresh_from_db()  # read it back as stored, with 2 decimal places
        self.assertEqual(str(self.bodija), "Bodija Market, Ibadan")
        self.assertEqual(str(self.rice), "Rice (50kg bag)")
        self.assertEqual(str(report), "Rice at Bodija Market: ₦85000.00")

    def test_reports_are_listed_newest_first(self):
        older = PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal("80000"))
        newer = PriceReport.objects.create(item=self.rice, market=self.mile12, price=Decimal("90000"))
        self.assertEqual(list(PriceReport.objects.all()), [newer, older])

    def test_item_with_reports_cannot_be_deleted(self):
        PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal("85000"))
        with self.assertRaises(ProtectedError):
            self.rice.delete()

    def test_market_with_reports_cannot_be_deleted(self):
        PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal("85000"))
        with self.assertRaises(ProtectedError):
            self.bodija.delete()


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class FormTests(PriceWatchTestCase):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def form(self, price, photo=None):
        data = {"item": self.rice.pk, "market": self.bodija.pk, "price": price, "note": ""}
        files = {"photo": photo} if photo else {}
        return PriceReportForm(data=data, files=files)

    def test_valid_price_is_accepted(self):
        self.assertTrue(self.form("85000").is_valid())

    def test_zero_price_is_rejected(self):
        form = self.form("0")
        self.assertFalse(form.is_valid())
        self.assertIn("Price must be more than zero.", form.errors["price"])

    def test_negative_price_is_rejected(self):
        self.assertFalse(self.form("-500").is_valid())

    def test_price_with_extra_zeros_is_rejected(self):
        form = self.form("10000001")
        self.assertFalse(form.is_valid())
        self.assertIn("That looks too high. Check for extra zeros.", form.errors["price"])

    def test_highest_allowed_price_is_accepted(self):
        self.assertTrue(self.form("10000000").is_valid())

    def test_real_small_photo_is_accepted(self):
        self.assertTrue(self.form("85000", make_image()).is_valid())

    def test_file_that_is_not_an_image_is_rejected(self):
        fake = SimpleUploadedFile("tag.png", b"this is not an image", content_type="image/png")
        form = self.form("85000", fake)
        self.assertFalse(form.is_valid())
        self.assertIn("photo", form.errors)

    def test_photo_over_3mb_is_rejected(self):
        big = make_image()
        big.size = 3 * 1024 * 1024 + 1  # report a size just over the limit
        form = self.form("85000", big)
        self.assertFalse(form.is_valid())
        self.assertIn("Photo must be 3MB or smaller.", form.errors["photo"])


class ViewTests(PriceWatchTestCase):
    def test_home_shows_at_most_ten_latest_reports(self):
        for i in range(12):
            PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal(80000 + i))
        response = self.client.get(reverse("prices:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["latest_reports"]), 10)

    def test_item_page_shows_lowest_average_highest_and_cheapest(self):
        PriceReport.objects.create(item=self.rice, market=self.bodija, price=Decimal("80000"))
        PriceReport.objects.create(item=self.rice, market=self.mile12, price=Decimal("90000"))
        response = self.client.get(reverse("prices:item_detail", args=[self.rice.pk]))
        self.assertEqual(response.status_code, 200)
        stats = response.context["stats"]
        self.assertEqual(stats["lowest"], Decimal("80000"))
        self.assertEqual(stats["highest"], Decimal("90000"))
        self.assertEqual(stats["average"], Decimal("85000"))
        self.assertEqual(response.context["cheapest"].market, self.bodija)

    def test_item_page_with_no_reports_says_so(self):
        response = self.client.get(reverse("prices:item_detail", args=[self.rice.pk]))
        self.assertContains(response, "No prices reported for this item yet.")

    def test_missing_item_returns_404(self):
        response = self.client.get(reverse("prices:item_detail", args=[9999]))
        self.assertEqual(response.status_code, 404)

    def test_report_form_page_loads(self):
        response = self.client.get(reverse("prices:report_price"))
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["form"], PriceReportForm)

    def test_valid_report_is_saved_and_redirects_to_item_page(self):
        data = {"item": self.rice.pk, "market": self.mile12.pk, "price": "88000", "note": "After the rain"}
        response = self.client.post(reverse("prices:report_price"), data, follow=True)
        self.assertRedirects(response, reverse("prices:item_detail", args=[self.rice.pk]))
        self.assertEqual(PriceReport.objects.count(), 1)
        self.assertContains(response, "has been recorded")

    def test_invalid_report_is_not_saved_and_shows_errors(self):
        data = {"item": self.rice.pk, "market": self.mile12.pk, "price": "0", "note": ""}
        response = self.client.post(reverse("prices:report_price"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PriceReport.objects.count(), 0)
        self.assertContains(response, "Price must be more than zero.")


class SecurityTests(PriceWatchTestCase):
    def test_form_post_without_csrf_token_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        data = {"item": self.rice.pk, "market": self.bodija.pk, "price": "85000", "note": ""}
        response = client.post(reverse("prices:report_price"), data)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(PriceReport.objects.count(), 0)

    def test_script_in_a_note_is_escaped_not_run(self):
        PriceReport.objects.create(
            item=self.rice, market=self.bodija, price=Decimal("85000"),
            note="<script>alert('x')</script>",
        )
        response = self.client.get(reverse("prices:item_detail", args=[self.rice.pk]))
        self.assertNotContains(response, "<script>alert('x')</script>")
        self.assertContains(response, "&lt;script&gt;")
