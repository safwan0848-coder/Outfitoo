import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'outfito.settings')
django.setup()
from django.conf import settings
import razorpay

key_id = (settings.RAZORPAY_KEY_ID or "").strip(' "\'')
key_secret = (settings.RAZORPAY_KEY_SECRET or "").strip(' "\'')

if not key_id or not key_secret:
    print("RAZORPAY CONFIG MISSING: set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in the environment.")
    raise SystemExit(1)

client = razorpay.Client(auth=(key_id, key_secret))
try:
    client.order.all()
    print("Razorpay authentication succeeded.")
except Exception as e:
    print("Razorpay authentication failed:", type(e).__name__)
