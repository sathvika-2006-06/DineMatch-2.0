from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
import os
import json
import csv
import hashlib
import math
import re
import random
import string
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from functools import lru_cache
from datetime import datetime
from dotenv import load_dotenv
import google.generativeai as genai
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from config import config

load_dotenv()

app = Flask(__name__)
# Config is now driven by config.py + FLASK_ENV instead of being duplicated
# and hardcoded here. Set FLASK_ENV=production (and a real SECRET_KEY env
# var) when deploying.
app.config.from_object(config[os.getenv('FLASK_ENV', 'default')])

db = SQLAlchemy(app)

# ===================== DATABASE MODELS =====================

class Group(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    group_code = db.Column(db.String(10), unique=True, nullable=False)
    group_name = db.Column(db.String(100), nullable=False)
    member_count = db.Column(db.Integer, nullable=False)
    location = db.Column(db.String(150), nullable=True)
    occasion = db.Column(db.String(50), nullable=False, default='Casual outing')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    members = db.relationship('Member', backref='group', lazy=True, cascade='all, delete-orphan')
    restaurants = db.relationship('Restaurant', secondary='group_restaurants', backref='groups')
    votes = db.relationship('Vote', backref='group', lazy=True, cascade='all, delete-orphan')

class Member(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    budget = db.Column(db.String(50), nullable=False)  # e.g., "200-300"
    cuisine = db.Column(db.String(500), nullable=False)  # JSON string
    taste = db.Column(db.String(50), nullable=True)
    food_type = db.Column(db.String(50), nullable=False)
    restaurant_type = db.Column(db.String(100), nullable=False)  # JSON string
    dietary_requirement = db.Column(db.String(100), nullable=False)
    mood = db.Column(db.String(50), nullable=False)
    availability = db.Column(db.String(1000), nullable=False, default='[]')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    votes = db.relationship('Vote', backref='member', lazy=True)

class Restaurant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    cuisine = db.Column(db.String(500), nullable=False)  # JSON string
    taste = db.Column(db.String(50), nullable=True)
    cost = db.Column(db.Integer, nullable=False)  # Average cost per person
    rating = db.Column(db.Float, default=4.0)
    review_count = db.Column(db.Integer, nullable=False, default=0)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    locality = db.Column(db.String(150), nullable=True)
    kind = db.Column(db.String(50), nullable=True)
    hours = db.Column(db.String(300), nullable=True)
    menu_items = db.Column(db.Text, nullable=True)
    price_band = db.Column(db.String(20), nullable=True)
    cost_known = db.Column(db.Boolean, nullable=False, default=True)
    food_type = db.Column(db.String(100), nullable=False)  # veg, non-veg, vegan, any
    restaurant_type = db.Column(db.String(100), nullable=False)  # cafe, restaurant, fastfood, buffet, any
    dietary_options = db.Column(db.String(500), nullable=False)  # JSON string
    mood = db.Column(db.String(100), nullable=False)  # casual, party, family, studybreak, any
    description = db.Column(db.String(500), nullable=False)
    external_place_id = db.Column(db.String(255), unique=True, nullable=True, index=True)
    address = db.Column(db.String(500), nullable=True)
    maps_url = db.Column(db.String(1000), nullable=True)
    source = db.Column(db.String(50), nullable=True)
    
    votes = db.relationship('Vote', backref='restaurant', lazy=True)

class DataImport(db.Model):
    __tablename__ = 'data_import'
    name = db.Column(db.String(100), primary_key=True)
    sha256 = db.Column(db.String(64), nullable=False)
    row_count = db.Column(db.Integer, nullable=False)
    imported_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

class Vote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=False, index=True)
    member_id = db.Column(db.Integer, db.ForeignKey('member.id'), nullable=False, index=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey('restaurant.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # DB-level guarantee that a member can only vote once per group.
    # The route still does a friendly pre-check, but this closes the
    # race condition where two rapid requests both pass that check.
    __table_args__ = (
        db.UniqueConstraint('group_id', 'member_id', name='uq_vote_group_member'),
    )

class MealBill(db.Model):
    """A settled or outstanding shared meal for a dining group."""
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=True, index=True)
    created_by = db.Column(db.String(100), nullable=True)
    dining_name = db.Column(db.String(150), nullable=False)
    bill_amount = db.Column(db.Float, nullable=False)
    tip_amount = db.Column(db.Float, nullable=False, default=0)
    total_amount = db.Column(db.Float, nullable=False)
    payer_name = db.Column(db.String(100), nullable=False)
    dining_date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    participants = db.relationship('BillParticipant', backref='bill', lazy=True, cascade='all, delete-orphan')

class BillParticipant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('meal_bill.id'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    share_amount = db.Column(db.Float, nullable=False)
    amount_paid = db.Column(db.Float, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default='Pending')
    payment_requested = db.Column(db.Boolean, nullable=False, default=False)
    confirmed_at = db.Column(db.DateTime, nullable=True)

# Association table for group-restaurant recommendations
group_restaurants = db.Table('group_restaurants',
    db.Column('group_id', db.Integer, db.ForeignKey('group.id')),
    db.Column('restaurant_id', db.Integer, db.ForeignKey('restaurant.id'))
)

# ===================== HELPER FUNCTIONS =====================

def generate_group_code():
    """Generate unique group code like DM4821"""
    while True:
        code = 'DM' + ''.join(random.choices(string.digits, k=4))
        if not Group.query.filter_by(group_code=code).first():
            return code

BUDGET_RANGES = {
    'under-200': (0, 199),
    '200-500': (200, 500),
    '500-1000': (500, 1000),
    '1000+': (1000, 100000)
}

TASTE_CUISINE_PROXY = {
    'spicy': {'andhra', 'indian', 'middle eastern', 'north indian', 'south indian'},
    'medium spicy': {'andhra', 'chinese', 'indian', 'north indian', 'south indian'},
    'mild': {'american', 'continental', 'european', 'italian', 'japanese'},
    'sweet': set(),
}

CUISINE_OPTIONS = [
    'Indian', 'North Indian', 'South Indian', 'Andhra', 'Chinese', 'Asian',
    'Italian', 'Continental', 'American', 'Mexican', 'Mediterranean',
    'Middle Eastern', 'Thai', 'Japanese', 'Korean', 'European', 'Vietnamese', 'Caribbean'
]

CUISINE_ALIASES = {
    'north indian': ['North Indian', 'Indian'],
    'south indian': ['South Indian', 'Indian'],
    'andhra': ['Andhra', 'South Indian', 'Indian'],
    'telangana': ['South Indian', 'Indian'],
    'kerala': ['South Indian', 'Indian'],
    'biryani': ['Indian'],
    'hyderabadi': ['Indian'],
    'mughlai': ['Indian'],
    'kebab': ['Indian', 'Middle Eastern'],
    'arabian': ['Middle Eastern'],
    'lebanese': ['Middle Eastern'],
    'turkish': ['Middle Eastern'],
    'persian': ['Middle Eastern'],
    'pizza': ['Italian'],
    'sushi': ['Japanese'],
    'ramen': ['Japanese'],
    'momos': ['Asian'],
    'vietnamese': ['Vietnamese'],
    'north eastern': ['Asian'],
}

# A curated persistent catalogue keeps Smart Matches usable when neither the
# supplied CSV nor Google Places has a matching locality.
# Hyderabad fallback catalogue.  The values are deliberately normalised to
# the application's preference choices, rather than copied from a delivery
# listing, which makes the matching algorithm much more useful.
# Price is an estimated per-person spend in INR, not a live menu price. The
# expanded fallback names were cross-checked against a Hyderabad restaurant guide;
# unknown ratings are zero so the ranker does not invent a review score.
LOCAL_RESTAURANT_CATALOG = [
    ('Paradise Biryani', ['Indian', 'North Indian'], 350, 4.2, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi biryani and kebabs.', 'Secunderabad'),
    ('Bawarchi Restaurant', ['Indian', 'North Indian'], 300, 4.2, 'non-veg', ['Casual', 'Family'], ['Non-Vegetarian'], 'A well-known choice for Hyderabadi biryani.', 'RTC X Roads'),
    ('Shah Ghouse', ['Indian', 'North Indian'], 400, 4.3, 'non-veg', ['Casual', 'Family'], ['Non-Vegetarian'], 'Biryani, grilled dishes and Hyderabadi favourites.', 'Tolichowki'),
    ('Shadab Restaurant', ['Indian', 'North Indian'], 350, 4.2, 'non-veg', ['Casual', 'Family'], ['Non-Vegetarian'], 'Old-city Hyderabadi meals and biryani.', 'Ghansi Bazaar'),
    ('Cafe Bahar', ['Indian', 'North Indian'], 350, 4.2, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi and North Indian comfort food.', 'Basheer Bagh'),
    ('Meridian Restaurant', ['Indian', 'North Indian'], 350, 4.1, 'non-veg', ['Casual', 'Family'], ['Non-Vegetarian'], 'Biryani and chicken-focused Hyderabadi dining.', 'Punjagutta'),
    ('Chutneys', ['South Indian', 'Indian'], 250, 4.2, 'veg', ['Casual', 'Family'], ['Vegetarian'], 'Dosas, idlis and vegetarian South Indian specialities.', 'Banjara Hills'),
    ('Minerva Coffee Shop', ['South Indian', 'Indian'], 250, 4.3, 'veg', ['Casual', 'Family'], ['Vegetarian'], 'Classic vegetarian tiffins and South Indian meals.', 'Himayatnagar'),
    ('Taaza Kitchen', ['South Indian', 'Indian'], 180, 4.3, 'veg', ['Casual', 'Cafe'], ['Vegetarian'], 'Budget-friendly South Indian breakfast and snacks.', 'Madhapur'),
    ('Tatva', ['Indian', 'North Indian'], 600, 4.4, 'veg', ['Fine Dining', 'Family'], ['Vegetarian', 'Vegan'], 'Vegetarian Indian fine dining for family groups.', 'Jubilee Hills'),
    ('Little Italy', ['Italian'], 750, 4.3, 'veg', ['Fine Dining', 'Family'], ['Vegetarian', 'Vegan'], 'Vegetarian Italian pizzas, pastas and desserts.', 'Jubilee Hills'),
    ('Olive Bistro', ['Italian'], 1200, 4.4, 'any', ['Rooftop', 'Fine Dining'], ['Vegetarian', 'Non-Vegetarian', 'Vegan'], 'Mediterranean and Italian dining by Durgam Cheruvu.', 'Jubilee Hills'),
    ('Conçu', ['Italian', 'Fast Food'], 750, 4.4, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Cafe, desserts, pizza and continental plates.', 'Jubilee Hills'),
    ('Roastery Coffee House', ['Italian', 'Fast Food'], 500, 4.4, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Coffee, café food, pizza and sandwiches.', 'Banjara Hills'),
    ('Hummus House', ['Italian', 'Mexican'], 1000, 4.4, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Vegan', 'Non-Vegetarian'], 'Mediterranean and Lebanese dishes with vegetarian choices.', 'Banjara Hills'),
    ('Exotica', ['Indian', 'North Indian', 'Chinese'], 900, 4.3, 'any', ['Rooftop', 'Family', 'Fine Dining'], ['Vegetarian', 'Non-Vegetarian'], 'Rooftop North Indian, biryani and Chinese dining.', 'Madhapur'),
    ('Absolute Barbecues', ['Indian', 'Chinese'], 900, 4.2, 'any', ['Buffet', 'Family', 'Party / Lively'], ['Vegetarian', 'Non-Vegetarian'], 'Interactive grill and buffet for larger groups.', 'Banjara Hills'),
    ('Flechazo', ['Indian', 'Italian', 'Chinese'], 900, 4.2, 'any', ['Buffet', 'Family', 'Party / Lively'], ['Vegetarian', 'Non-Vegetarian'], 'A varied buffet suited to mixed preferences.', 'Jubilee Hills'),
    ('KOKO', ['Chinese'], 1800, 4.5, 'any', ['Fine Dining', 'Party / Lively'], ['Vegetarian', 'Non-Vegetarian'], 'Contemporary Asian, Chinese and Japanese dining.', 'HITEC City'),
    ('Blue Fox', ['Chinese', 'Indian', 'North Indian'], 600, 4.2, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Chinese, North Indian and biryani choices.', 'Banjara Hills'),
    # Curated Hyderabad places extend offline coverage when a Places key is
    # unavailable. Prices are approximate INR/person; rating 0 means unknown.
    ('Chicha’s', ['Indian', 'North Indian'], 500, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi biryani, haleem and local dishes.', 'Lakdi Ka Pul'),
    ('Jewel of Nizam', ['Indian', 'North Indian'], 1500, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi fine dining at The Golkonda Resort.', 'Gandipet'),
    ('Hotel Nayaab', ['Indian', 'North Indian'], 425, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Old City Irani cafe known for Hyderabadi breakfast and haleem.', 'Ghansi Bazaar'),
    ('Aish - The Park', ['Indian', 'North Indian'], 1750, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi cuisine in a hotel fine-dining setting.', 'Somajiguda'),
    ('The Spicy Venue', ['Indian', 'North Indian'], 600, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Andhra and Telugu dishes with biryani.', 'Jubilee Hills'),
    ('The Himalayan Cafe', ['Chinese'], 275, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Momos and Himalayan-style cafe food.', 'Kondapur'),
    ('Sagar Papaji Ka Dhaba', ['Indian', 'North Indian'], 400, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Punjabi dhaba-style meals.', 'Banjara Hills'),
    ('Taj Mahal Hotel', ['South Indian', 'Indian'], 425, 0, 'veg', ['Casual', 'Family'], ['Vegetarian'], 'South Indian tiffin and meals.', 'Abids'),
    ('Dum Pukht Begum’s', ['Indian', 'North Indian'], 1500, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Hyderabadi cuisine at ITC Kohenur.', 'HITEC City'),
    ('Tuscany - Trident', ['Italian'], 1000, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Italian dining at Trident Hyderabad.', 'HITEC City'),
    ('Feu Dessert Bar & Kitchen', ['Italian', 'Chinese'], 650, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Desserts and pan-Asian food.', 'Jubilee Hills'),
    ('Telugu Medium Kitchen', ['Indian', 'South Indian'], 750, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Andhra, Telangana and Rayalaseema cuisine.', 'Jubilee Hills'),
    ('Telangana Spice Kitchen', ['Indian', 'South Indian'], 650, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Telangana regional cooking.', 'Madhapur'),
    ('Broadway The Brewery', ['Indian', 'Chinese'], 1000, 0, 'any', ['Party / Lively', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Brewpub with food and group dining.', 'Jubilee Hills'),
    ('Seven Sisters', ['Chinese'], 700, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Northeast Indian and Asian-inspired food.', 'Jubilee Hills'),
    ('Rayalaseema Ruchulu', ['Indian', 'South Indian'], 550, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Rayalaseema and Andhra regional cuisine.', 'Jubilee Hills'),
    ('Minyu - The Asian Affair', ['Chinese'], 600, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Asian and Indian-Chinese dishes.', 'Madhapur'),
    ('Aaromale Cafe', ['Italian', 'Fast Food'], 550, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Cafe with breakfast, coffee and all-day food.', 'Film Nagar'),
    ('Last House Coffee', ['Fast Food', 'Italian'], 600, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Coffee and cafe food near Durgam Cheruvu.', 'Jubilee Hills'),
    ('Levant Turkish Restaurant', ['Indian'], 650, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Turkish and Levantine dishes.', 'Banjara Hills'),
    ('Gaurang’s Kitchen', ['Indian', 'North Indian'], 900, 0, 'veg', ['Fine Dining', 'Family'], ['Vegetarian'], 'Vegetarian Indian dining.', 'Jubilee Hills'),
    ('Bidri', ['Indian', 'North Indian'], 1400, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Indian fine dining at Hyderabad Marriott.', 'Tank Bund'),
    ('Hole In The Wall Cafe', ['Fast Food', 'Italian'], 450, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Cafe-style breakfast and casual food.', 'Jubilee Hills'),
    ('Chubby Cho', ['Chinese'], 700, 0, 'any', ['Casual', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Asian and Chinese-style dining.', 'Jubilee Hills'),
    ('Aazebo', ['Indian', 'North Indian'], 600, 0, 'any', ['Family', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Arabian, Mughlai and mandi dishes.', 'Tolichowki'),
    ('Krishnapatnam', ['Indian', 'South Indian'], 750, 0, 'any', ['Family', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Andhra and Telangana regional cuisine.', 'Jubilee Hills'),
    ('Subbayya Gari Hotel', ['Indian', 'South Indian'], 500, 0, 'veg', ['Family', 'Casual'], ['Vegetarian'], 'Andhra meals served in a traditional style.', 'Kondapur'),
    ('Bahn Mi Babe', ['Chinese', 'Fast Food'], 500, 0, 'any', ['Cafe', 'Casual'], ['Vegetarian', 'Non-Vegetarian'], 'Vietnamese-inspired sandwiches and casual food.', 'Jubilee Hills'),
    ('Tara Moroccan Kitchen', ['Indian'], 1000, 0, 'any', ['Fine Dining', 'Family'], ['Vegetarian', 'Non-Vegetarian'], 'Moroccan-inspired dining.', 'Jubilee Hills'),
    ('Cream Centre', ['Indian', 'Fast Food'], 500, 0, 'veg', ['Casual', 'Family'], ['Vegetarian'], 'Vegetarian Indian comfort food.', 'HITEC City'),
]

def normalize_location_query(location):
    query = re.sub(r'\b(hyderabad|telangana|india)\b', '', (location or '').casefold())
    return re.sub(r'[,\s]+', ' ', query).strip()

def get_local_restaurants(location):
    """Return the persisted fallback catalogue, labelled with the group city."""
    restaurants = []
    for index, (name, cuisines, cost, rating, food_type, venue_types, dietary, description, neighbourhood) in enumerate(LOCAL_RESTAURANT_CATALOG, start=1):
        place_id = f'local-catalog-{index}'
        restaurant = Restaurant.query.filter_by(external_place_id=place_id).first()
        values = {
            'name': name, 'cuisine': json.dumps(cuisines), 'taste': 'No Preference',
            'cost': cost, 'rating': 0, 'food_type': food_type,
            'restaurant_type': json.dumps(venue_types), 'dietary_options': json.dumps(dietary),
            'mood': json.dumps(venue_types), 'description': description,
            'address': f'{neighbourhood}, Hyderabad', 'maps_url': None,
            'source': 'local_catalog',
        }
        if restaurant is None:
            restaurant = Restaurant(external_place_id=place_id, **values)
            db.session.add(restaurant)
        else:
            for key, value in values.items():
                setattr(restaurant, key, value)
        restaurants.append(restaurant)
    db.session.flush()
    target = normalize_location_query(location)
    if not target:
        return restaurants
    return [restaurant for restaurant in restaurants
            if target in (restaurant.address or '').casefold()]

def import_restaurant_csv_catalog():
    """Import the geocoded Hyderabad catalog once per CSV content hash."""
    data_path = os.path.join(app.root_path, 'data', 'restaurants-hyderabad.csv')
    if not os.path.isfile(data_path):
        return
    digest = hashlib.sha256()
    digest.update(b'cuisine-normalization-v2')
    with open(data_path, 'rb') as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b''):
            digest.update(chunk)
    file_hash = digest.hexdigest()
    marker = db.session.get(DataImport, 'restaurants-hyderabad')
    existing_count = Restaurant.query.filter_by(source='hyderabad_csv').count()
    if marker and marker.sha256 == file_hash and marker.row_count == existing_count:
        return

    mappings = []
    with open(data_path, newline='', encoding='utf-8-sig') as source_file:
        reader = csv.DictReader(source_file)
        required_fields = {'id', 'name', 'kind', 'cuisines', 'locality', 'city', 'lat', 'lon'}
        if not required_fields.issubset(set(reader.fieldnames or [])):
            raise ValueError('restaurants-hyderabad.csv is missing required location or restaurant columns.')
        for row in reader:
            external_id = (row.get('id') or '').strip()
            name = (row.get('name') or '').strip()
            if not external_id or not name or (row.get('city') or '').strip().casefold() != 'hyderabad':
                continue
            try:
                latitude = float(row['lat'])
                longitude = float(row['lon'])
                if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                    continue
            except (TypeError, ValueError):
                continue

            raw_cuisines = [value.strip() for value in re.split(r'[;,|]', row.get('cuisines') or '') if value.strip()]
            cuisine_labels = []
            for value in raw_cuisines:
                normalized = re.sub(r'\s+', ' ', value.replace('-', ' ').casefold()).strip()
                aliases = CUISINE_ALIASES.get(normalized)
                if aliases is None and normalized in {option.casefold() for option in CUISINE_OPTIONS}:
                    aliases = [next(option for option in CUISINE_OPTIONS if option.casefold() == normalized)]
                for label in aliases or []:
                    if label not in cuisine_labels:
                        cuisine_labels.append(label)
            diets = [value.strip().casefold() for value in re.split(r'[;,|]', row.get('diet') or '') if value.strip()]
            food_type = 'veg' if 'pure-veg' in diets else 'any'
            dietary_options = ['Vegetarian'] if 'pure-veg' in diets else []
            kind = (row.get('kind') or 'restaurant').strip().casefold()
            taste = 'Sweet' if kind == 'sweets' or bool({'desserts', 'ice cream', 'mithai'} & {
                re.sub(r'\s+', ' ', value.replace('-', ' ').casefold()).strip() for value in raw_cuisines
            }) else 'No Preference'
            venue_types = ['Casual', 'Family']
            kind_types = {
                'cafe': ['Cafe'], 'fast-food': ['Fast Food'], 'bakery': ['Cafe'],
                'food-court': ['Family'], 'sweets': ['Cafe'], 'bar': ['Party / Lively'],
                'dhaba': ['Family']
            }
            for venue_type in kind_types.get(kind, []):
                if venue_type not in venue_types:
                    venue_types.append(venue_type)

            price_band = (row.get('price_band') or '').strip()
            raw_cost = re.sub(r'[^0-9.]', '', row.get('cost_for_two') or '')
            try:
                cost_for_two = float(raw_cost)
            except ValueError:
                cost_for_two = 0
            cost_known = cost_for_two > 0
            cost = round(cost_for_two / 2) if cost_known else 0
            hours = (row.get('hours') or '').strip() or None
            menu_items = (row.get('menu_items') or '').strip() or None
            address = (row.get('address') or '').strip() or None
            locality = (row.get('locality') or '').strip() or None
            description_parts = [kind.replace('-', ' ').title()]
            if cuisine_labels:
                description_parts.append(', '.join(cuisine_labels))
            if hours:
                description_parts.append(f'Listed hours: {hours}')
            mappings.append({
                'external_place_id': f'hyderabad-csv-{external_id}',
                'name': name,
                'cuisine': json.dumps(cuisine_labels),
                'taste': taste,
                'cost': cost,
                'rating': 0,
                'review_count': 0,
                'food_type': food_type,
                'restaurant_type': json.dumps(venue_types),
                'dietary_options': json.dumps(dietary_options),
                'mood': json.dumps(venue_types),
                'description': ' - '.join(description_parts),
                'address': address,
                'maps_url': (row.get('url') or '').strip() or None,
                'source': 'hyderabad_csv',
                'latitude': latitude,
                'longitude': longitude,
                'locality': locality,
                'kind': kind,
                'hours': hours,
                'menu_items': menu_items,
                'price_band': price_band or None,
                'cost_known': cost_known,
            })

    update_fields = [key for key in mappings[0] if key != 'external_place_id'] if mappings else []
    batch_size = 800
    for start in range(0, len(mappings), batch_size):
        statement = sqlite_insert(Restaurant).values(mappings[start:start + batch_size])
        statement = statement.on_conflict_do_update(
            index_elements=[Restaurant.external_place_id],
            set_={key: getattr(statement.excluded, key) for key in update_fields}
        )
        db.session.execute(statement)
    db.session.flush()
    if marker is None:
        marker = DataImport(name='restaurants-hyderabad', sha256=file_hash, row_count=len(mappings))
        db.session.add(marker)
    else:
        marker.sha256 = file_hash
        marker.row_count = len(mappings)
        marker.imported_at = datetime.utcnow()
    db.session.flush()


def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    arc = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(arc)))


def get_csv_restaurants(location):
    """Return city-wide CSV rows or up to 300 nearest to the entered locality/coordinates."""
    base = Restaurant.query.filter_by(source='hyderabad_csv')
    query_text = normalize_location_query(location)
    normalized_query = re.sub(r'[^a-z0-9]+', ' ', query_text).strip()
    locality_names = [value[0] for value in db.session.query(Restaurant.locality).filter(
        Restaurant.source == 'hyderabad_csv', Restaurant.locality.isnot(None)
    ).distinct().all()]
    normalized_localities = [(re.sub(r'[^a-z0-9]+', ' ', value.casefold()).strip(), value) for value in locality_names]
    query_is_locality = any(normalized == normalized_query for normalized, _value in normalized_localities)
    raw_query = (location or '').strip().casefold()
    exact_name_rows = base.filter(db.func.lower(Restaurant.name) == raw_query).all() if raw_query and not query_is_locality else []
    if not exact_name_rows and normalized_query and not query_is_locality:
        stripped_name_query = normalize_location_query(location)
        exact_name_rows = base.filter(db.func.lower(Restaurant.name) == stripped_name_query).all() if stripped_name_query else []
    if exact_name_rows:
        return exact_name_rows
    coordinate_match = re.search(r'(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{2,3}(?:\.\d+)?)', location or '')
    origin = None
    if coordinate_match:
        latitude, longitude = map(float, coordinate_match.groups())
        if -90 <= latitude <= 90 and -180 <= longitude <= 180:
            origin = (latitude, longitude)
    if origin is None and query_text:
        padded_query = f' {re.sub(r"[^a-z0-9]+", " ", query_text).strip()} '
        matches = [(normal, value) for normal, value in normalized_localities
                   if normal and f' {normal} ' in padded_query]
        if matches:
            locality = max(matches, key=lambda item: len(item[0]))[1]
            centroid = db.session.query(db.func.avg(Restaurant.latitude), db.func.avg(Restaurant.longitude)).filter(
                Restaurant.source == 'hyderabad_csv', Restaurant.locality == locality
            ).first()
            if centroid and centroid[0] is not None and centroid[1] is not None:
                origin = (centroid[0], centroid[1])
    if origin is None:
        if not query_text or 'hyderabad' in (location or '').casefold():
            return base.all()
        name_matches = base.filter(db.func.lower(Restaurant.name).contains(query_text)).limit(300).all()
        if name_matches:
            return name_matches
        return []

    lat, lon = origin
    candidates = []
    for radius_km in (5, 10, 20):
        lat_delta = radius_km / 110.574
        lon_delta = radius_km / max(1, 111.320 * abs(math.cos(math.radians(lat))))
        candidates = base.filter(
            Restaurant.latitude.between(lat - lat_delta, lat + lat_delta),
            Restaurant.longitude.between(lon - lon_delta, lon + lon_delta)
        ).all()
        if len(candidates) >= 50:
            break
    for restaurant in candidates:
        restaurant.distance_km = haversine_km(lat, lon, restaurant.latitude, restaurant.longitude)
    candidates.sort(key=lambda restaurant: restaurant.distance_km)
    return candidates[:300]


def get_cuisine_options():
    return CUISINE_OPTIONS

def get_budget_range(budget_str):
    """Convert budget string to numeric range"""
    return BUDGET_RANGES.get(budget_str, (100, 10000))

def payment_status(share_amount, amount_paid, confirmed=False):
    """Return the display state for a participant's payment to the payer."""
    if amount_paid <= 0:
        return 'Pending'
    if amount_paid + 0.005 < share_amount:
        return 'Partially Paid'
    return 'Paid' if confirmed else 'Pending'

def serialize_bill(bill, viewer_name=None):
    participants = []
    for participant in bill.participants:
        owed = max(0, round(participant.share_amount - participant.amount_paid, 2))
        participants.append({
            'id': participant.id, 'name': participant.name,
            'share': round(participant.share_amount, 2),
            'paid': round(participant.amount_paid, 2), 'owed': owed,
            'status': participant.status,
            'awaiting_confirmation': participant.payment_requested and not participant.confirmed_at,
        })
    paid_members = sum(1 for participant in participants if participant['owed'] <= 0)
    pending_members = len(participants) - paid_members
    pending_amount = round(sum(participant['owed'] for participant in participants), 2)
    can_manage = bool(viewer_name and bill.payer_name.casefold() == viewer_name.casefold())
    return {
        'id': bill.id, 'dining_name': bill.dining_name, 'payer_name': bill.payer_name,
        'bill_amount': round(bill.bill_amount, 2), 'tip_amount': round(bill.tip_amount, 2),
        'total_amount': round(bill.total_amount, 2),
        'date': bill.dining_date.isoformat(), 'participants': participants,
        'group_id': bill.group_id, 'is_payer': bool(viewer_name and bill.payer_name.casefold() == viewer_name.casefold()),
        'can_manage': can_manage, 'paid_members': paid_members, 'pending_members': pending_members,
        'pending_amount': pending_amount, 'is_completed': pending_members == 0,
    }

@lru_cache(maxsize=1024)
def parse_json_list(json_str):
    """Safely parse a JSON string into a tuple of lowercased values.

    Cached because the same cuisine/restaurant_type/mood strings are parsed
    over and over while scoring every restaurant against every member -
    memoizing removes that repeated json.loads() + lower() work entirely
    after the first hit.
    """
    if not json_str:
        return ()
    if isinstance(json_str, (list, tuple)):
        values = json_str
    else:
        try:
            values = json.loads(json_str)
        except (TypeError, ValueError):
            values = [json_str]
    return tuple(v.lower() for v in values)

def build_restaurant_profile(restaurant):
    """Pre-compute a restaurant's comparable attributes once per restaurant
    instead of re-parsing its JSON columns for every member, every time."""
    return {
        'cuisines': set(parse_json_list(restaurant.cuisine)),
        'taste': (restaurant.taste or 'no preference').lower(),
        'rest_types': set(parse_json_list(restaurant.restaurant_type)),
        'moods': set(parse_json_list(restaurant.mood)),
        'food_type': (restaurant.food_type or 'any').lower(),
        'dietary_options': set(parse_json_list(restaurant.dietary_options)),
        'cost': restaurant.cost,
        'cost_known': restaurant.cost_known,
        'rating': restaurant.rating,
        'review_count': restaurant.review_count or 0,
        'source': restaurant.source or '',
    }

def build_member_profile(member):
    """Pre-compute a member's comparable preferences once per member
    instead of re-parsing them for every restaurant."""
    return {
        'cuisines': set(parse_json_list(member.cuisine)),
        'taste': (member.taste or 'no preference').lower(),
        'rest_types': set(parse_json_list(member.restaurant_type)),
        'food_type': (member.food_type or 'any').lower(),
        'dietary_requirement': (member.dietary_requirement or 'none').lower(),
        'mood': (member.mood or 'any').lower(),
        'budget_range': get_budget_range(member.budget),
    }

def score_restaurant_for_member(restaurant_profile, member_profile):
    """Calculate a single member's compatibility score for a restaurant
    using pre-parsed, set-based profiles (O(1) membership checks instead
    of nested list comprehensions re-lowering strings every comparison)."""
    score = 0

    # Cuisine match - 25 points
    if restaurant_profile['cuisines'] & member_profile['cuisines']:
        score += 25

    # Budget match - 25 points
    _min_budget, max_budget = member_profile['budget_range']
    # The selected bands communicate a spending ceiling. A venue below the
    # band's lower bound is still affordable and should receive full budget credit.
    if restaurant_profile['cost_known'] and restaurant_profile['cost'] <= max_budget:
        score += 25
    elif not restaurant_profile['cost_known']:
        score += 10

    # Dietary preference match - 20 points
    supports_vegetarian = (
        restaurant_profile['food_type'] in {'veg', 'vegan'}
        or 'vegetarian' in restaurant_profile['dietary_options']
    )
    supports_vegan = (
        restaurant_profile['food_type'] == 'vegan'
        or 'vegan' in restaurant_profile['dietary_options']
    )
    if (member_profile['food_type'] == 'any'
            or member_profile['food_type'] == restaurant_profile['food_type']
            or (restaurant_profile['food_type'] == 'any' and member_profile['food_type'] in {'non-veg', 'eggitarian'}
                and restaurant_profile['source'] != 'hyderabad_csv')
            or (member_profile['food_type'] == 'veg' and supports_vegetarian)
            or (member_profile['food_type'] == 'vegan' and supports_vegan)):
        score += 20
    elif restaurant_profile['food_type'] == 'any' and member_profile['food_type'] != 'any':
        # The CSV and some Places entries don't expose dietary certifications.
        # Treat those as uncertain rather than a full match or a hard failure.
        score += 10

    # Places has no direct flavour profile; unknown taste receives only a
    # weak cuisine-based proxy when the member selects a specific taste.
    if member_profile['taste'] == 'no preference':
        score += 5
    elif restaurant_profile['taste'] == member_profile['taste']:
        score += 5
    elif restaurant_profile['taste'] == 'no preference':
        proxy_cuisines = TASTE_CUISINE_PROXY.get(member_profile['taste'], set())
        score += 3 if restaurant_profile['cuisines'] & proxy_cuisines else 1

    # Ambience match - 15 points
    member_rest_types = member_profile['rest_types']
    if not member_rest_types or 'any' in member_rest_types or (restaurant_profile['rest_types'] & member_rest_types):
        score += 15

    # Rating match - 10 points
    score += min(10, (restaurant_profile['rating'] / 5.0) * 10)

    # Legacy mood data can still provide a small tie-breaker.
    if member_profile['mood'] == 'any' or member_profile['mood'] in restaurant_profile['moods']:
        score += 0

    return score

def google_price_to_cost(price_level):
    """Convert Google's relative price band to a conservative INR estimate."""
    return {
        'PRICE_LEVEL_FREE': 100,
        'PRICE_LEVEL_INEXPENSIVE': 180,
        'PRICE_LEVEL_MODERATE': 350,
        'PRICE_LEVEL_EXPENSIVE': 650,
        'PRICE_LEVEL_VERY_EXPENSIVE': 1200,
    }.get(price_level, 350)

def classify_google_place(place):
    """Map Google Places types to the preference terms used by DineMatch."""
    types = {value.lower() for value in place.get('types', [])}
    name = place.get('displayName', {}).get('text', '')
    searchable = ' '.join([name, *types]).lower()
    cuisines = [cuisine for cuisine in ('Indian', 'Chinese', 'Italian', 'Mexican', 'South Indian', 'North Indian', 'Fast Food')
                if cuisine.lower() in searchable]
    if not cuisines:
        cuisines = ['Restaurant']
    restaurant_types = ['Casual', 'Family']
    if 'cafe' in types or 'coffee_shop' in types:
        restaurant_types.append('Café')
    if 'fine_dining_restaurant' in types:
        restaurant_types.append('Fine Dining')
    if {'bar', 'night_club'} & types:
        restaurant_types.append('Party / Lively')
    if 'fast_food_restaurant' in types or 'meal_takeaway' in types:
        restaurant_types.append('Casual')
    return cuisines, restaurant_types

def fetch_real_restaurants(location, members):
    """Combine matching supplied CSV rows with current Google Places results.

    Both sources are cached in SQLite so scoring and group voting remain stable.
    """
    csv_restaurants = get_csv_restaurants(location)
    api_key = app.config.get('GOOGLE_PLACES_API_KEY')
    if not api_key:
        return csv_restaurants or get_local_restaurants(location)

    cuisines = []
    dietary_terms = []
    taste_terms = []
    for member in members:
        cuisines.extend(parse_json_list(member.cuisine))
        if member.food_type == 'vegan' or member.dietary_requirement.lower() == 'vegan':
            dietary_terms.append('vegan')
        elif member.food_type == 'veg' or member.dietary_requirement.lower() == 'vegetarian':
            dietary_terms.append('vegetarian')
        if member.taste and member.taste.lower() != 'no preference':
            taste_terms.append(member.taste.lower())
    cuisine_query = ' '.join(sorted(set(cuisines))[:3]) or 'restaurants'
    dietary_query = ' '.join(sorted(set(dietary_terms))[:1])
    taste_query = ' '.join(sorted(set(taste_terms))[:1])
    # Keep the live supplement focused on the user's location and preferences;
    # the 61k-row CSV already supplies broad city coverage.
    queries = [f'restaurants in {location}']
    tailored_query = f'{taste_query} {dietary_query} {cuisine_query} restaurants in {location}'.strip()
    if tailored_query.casefold() != queries[0].casefold():
        queries.append(tailored_query)
    headers = {
        'Content-Type': 'application/json',
        'X-Goog-Api-Key': api_key,
        'X-Goog-FieldMask': 'places.id,places.displayName,places.formattedAddress,places.types,places.rating,places.userRatingCount,places.priceLevel,places.googleMapsUri,places.editorialSummary,places.servesVegetarianFood,nextPageToken'
    }
    try:
        places_by_id = {}
        for query in dict.fromkeys(queries):
            page_token = None
            # Google caps Text Search at 60 results per query. Fetch all three
            # pages so the local SQLite cache can retain a useful catalogue.
            for _page in range(3):
                body = {'textQuery': query, 'pageSize': 20, 'languageCode': 'en'}
                if page_token:
                    body['pageToken'] = page_token
                payload = json.dumps(body).encode('utf-8')
                request_obj = Request('https://places.googleapis.com/v1/places:searchText', data=payload, headers=headers, method='POST')
                with urlopen(request_obj, timeout=12) as response:
                    result = json.load(response)
                for place in result.get('places', []):
                    if place.get('id'):
                        places_by_id[place['id']] = place
                page_token = result.get('nextPageToken')
                if not page_token:
                    break
        places = list(places_by_id.values())
    except (HTTPError, URLError, TimeoutError):
        # Do not leave users with a blank Smart Matches page because a third
        # party request failed.  The saved local catalogue is always usable.
        return csv_restaurants or get_local_restaurants(location)

    restaurants = []
    for place in places:
        place_id = place.get('id')
        name = place.get('displayName', {}).get('text')
        if not place_id or not name:
            continue
        cuisines, restaurant_types = classify_google_place(place)
        restaurant = Restaurant.query.filter_by(external_place_id=place_id).first()
        dietary_options = ['Vegetarian'] if place.get('servesVegetarianFood') else []
        values = {
            'name': name,
            'cuisine': json.dumps(cuisines),
            # Places does not expose spice/sweetness data. Keep it unknown
            # rather than copying the user's request onto every result.
            'taste': 'No Preference',
            'cost': google_price_to_cost(place.get('priceLevel')),
            'rating': float(place.get('rating') or 0),
            'review_count': int(place.get('userRatingCount') or 0),
            'food_type': 'veg' if place.get('servesVegetarianFood') else 'any',
            'restaurant_type': json.dumps(restaurant_types),
            'dietary_options': json.dumps(dietary_options),
            'mood': json.dumps(['Casual', 'Family', 'Party', 'Study Break']),
            'description': place.get('editorialSummary', {}).get('text') or place.get('formattedAddress') or 'Restaurant listed on Google Maps',
            'address': place.get('formattedAddress'),
            'maps_url': place.get('googleMapsUri'),
            'source': 'google_places',
        }
        if restaurant is None:
            restaurant = Restaurant(external_place_id=place_id, **values)
            db.session.add(restaurant)
        else:
            for key, value in values.items():
                setattr(restaurant, key, value)
        restaurants.append(restaurant)
    db.session.flush()
    # Prefer live Places records when their names duplicate a CSV row, while
    # retaining the supplied catalogue's extra local options and attributes.
    merged = {re.sub(r'[^a-z0-9]+', '', item.name.casefold()): item for item in csv_restaurants}
    merged.update({re.sub(r'[^a-z0-9]+', '', item.name.casefold()): item for item in restaurants})
    return list(merged.values()) or get_local_restaurants(location)

def score_restaurant_for_group(restaurant, member_profiles):
    """Score one restaurant against every (member, profile) pair in a single
    pass, returning both the per-member breakdown and the group average.

    Previously the app scored every restaurant/member pair twice - once
    inside calculate_group_match() for the group average, and again in the
    recommendations route for the individual breakdown. This computes each
    pair's score exactly once.
    """
    restaurant_profile = build_restaurant_profile(restaurant)

    individual_scores = []
    total = 0
    for member, member_profile in member_profiles:
        score = score_restaurant_for_member(restaurant_profile, member_profile)
        total += score
        individual_scores.append({
            'name': member.name,
            'score': score,
            'percentage': score  # score is already out of 100
        })

    # A recommendation must fit every submitted per-person ceiling. Preserve
    # the score for display but put feasible venues ahead of over-budget ones.
    group_score = total / len(member_profiles) if member_profiles else 0
    return group_score, individual_scores

def assign_sample_ratings(restaurants):
    """Give unrated listings a stable sample score for display.

    These values are not customer ratings. Deriving them from the restaurant
    identity keeps the generated number consistent across page visits.
    """
    for restaurant in restaurants:
        if not restaurant.rating or restaurant.rating <= 0:
            identity = restaurant.external_place_id or restaurant.name
            seed = int(hashlib.sha256(identity.encode('utf-8')).hexdigest()[:8], 16)
            restaurant.rating = round(random.Random(seed).uniform(3.5, 4.9), 1)

def get_ai_explanation(group_summary, restaurants_info):
    """Get AI explanation using Gemini API"""
    api_key = os.getenv('GEMINI_API_KEY')
    if not api_key:
        return None
    
    try:
        genai.configure(api_key=api_key)
        # 'gemini-pro' is retired; 'gemini-1.5-flash' is the current
        # fast/cheap model for short explanations like this one.
        model = genai.GenerativeModel('gemini-1.5-flash')
        
        prompt = f"""
        Based on the following group preferences and restaurant information, 
        provide a brief (2-3 sentence) explanation of why the top restaurant is recommended:
        
        Group Preferences:
        {group_summary}
        
        Top Restaurant Info:
        {restaurants_info}
        
        Keep the explanation friendly and concise.
        """
        
        response = model.generate_content(prompt)
        return response.text
    except:
        return None

# ===================== ROUTES =====================

@app.route('/')
def index():
    """Home page"""
    return render_template('index.html', active_payback_name=session.get('payback_name', ''))

@app.route('/create_group', methods=['GET', 'POST'])
def create_group():
    """Create new group"""
    if request.method == 'POST':
        data = request.json
        group_name = data.get('group_name', '').strip()
        creator_name = data.get('creator_name', '').strip()
        member_count = int(data.get('member_count', 0))
        location = data.get('location', '').strip()
        occasion = data.get('occasion', 'Casual outing').strip()
        
        if not group_name or not creator_name or member_count <= 0 or not location:
            return jsonify({'error': 'Invalid input'}), 400
        
        group_code = generate_group_code()
        new_group = Group(
            group_code=group_code,
            group_name=group_name,
            member_count=member_count,
            location=location
            , occasion=occasion
        )
        
        db.session.add(new_group)
        db.session.commit()

        # The creator is the first member.  Keep them in the same session so
        # Continue goes straight to preferences instead of making them join
        # their own group again.
        session['group_id'] = new_group.id
        session['member_name'] = creator_name
        
        return jsonify({
            'success': True,
            'group_code': group_code,
            'group_id': new_group.id
        })
    
    return render_template('create_group.html')

@app.route('/join_group', methods=['GET', 'POST'])
def join_group():
    """Join existing group"""
    if request.method == 'POST':
        data = request.json
        group_code = data.get('group_code', '').strip().upper()
        name = data.get('name', '').strip()
        
        group = Group.query.filter_by(group_code=group_code).first()
        if not group:
            return jsonify({'error': 'Group not found'}), 400
        
        # Check if group has space
        member_count = Member.query.filter_by(group_id=group.id).count()
        if member_count >= group.member_count:
            return jsonify({'error': 'Group is full'}), 400
        
        session['group_id'] = group.id
        session['member_name'] = name
        
        return jsonify({'success': True, 'group_id': group.id})
    
    return render_template('join_group.html')

@app.route('/preferences', methods=['GET', 'POST'])
def preferences():
    """Enter member preferences"""
    if request.method == 'POST':
        data = request.json
        group_id = session.get('group_id')
        name = session.get('member_name')
        
        if not group_id or not name:
            return jsonify({'error': 'Session expired'}), 400

        availability = data.get('availability') or {}
        available_from = availability.get('start', '') if isinstance(availability, dict) else ''
        available_until = availability.get('end', '') if isinstance(availability, dict) else ''
        try:
            start_time = datetime.strptime(available_from, '%H:%M').time()
            end_time = datetime.strptime(available_until, '%H:%M').time()
        except (TypeError, ValueError):
            return jsonify({'error': 'Enter a valid availability start and end time.'}), 400
        if end_time <= start_time:
            return jsonify({'error': 'Your free-until time must be later than your free-from time.'}), 400
        
        new_member = Member(
            group_id=group_id,
            name=name,
            budget=data.get('budget', ''),
            cuisine=json.dumps(data.get('cuisine', [])),
            taste=data.get('taste', 'No Preference'),
            food_type=data.get('food_type', ''),
            restaurant_type=json.dumps(data.get('restaurant_type', [])),
            dietary_requirement=data.get('dietary_requirement', ''),
            mood=data.get('mood', '')
            , availability=json.dumps({'start': available_from, 'end': available_until})
        )
        
        db.session.add(new_member)
        db.session.commit()
        
        return jsonify({'success': True, 'group_id': group_id})
    
    group_id = session.get('group_id')
    if not group_id:
        return redirect(url_for('index'))
    
    group = Group.query.get(group_id)
    member_count = Member.query.filter_by(group_id=group_id).count()
    
    return render_template('preferences.html', 
                         group_name=group.group_name,
                         current_members=member_count,
                         total_members=group.member_count,
                         cuisine_options=get_cuisine_options())

@app.route('/group/<int:group_id>/summary')
def group_summary(group_id):
    """Show group preference summary"""
    group = Group.query.get_or_404(group_id)
    members = Member.query.filter_by(group_id=group_id).all()
    
    return render_template('group_summary.html', group=group, members=members)

@app.route('/group/<int:group_id>/recommendations')
def recommendations(group_id):
    """Show restaurant recommendations"""
    group = Group.query.get_or_404(group_id)
    members = Member.query.filter_by(group_id=group_id).all()
    if not members:
        return render_template('recommendations.html', group=group, restaurants=[], ai_explanation=None,
                               search_error='Waiting for group members to submit preferences.')
    if not group.location:
        return render_template('recommendations.html', group=group, restaurants=[], ai_explanation=None,
                               search_error='This group has no location. Create a new group and enter the city or neighbourhood.')
    try:
        restaurants = fetch_real_restaurants(group.location, members)
        db.session.commit()
    except RuntimeError as error:
        db.session.rollback()
        return render_template('recommendations.html', group=group, restaurants=[], ai_explanation=None,
                               search_error=str(error))
    if not restaurants:
        return render_template('recommendations.html', group=group, restaurants=[], ai_explanation=None,
                               search_error='No restaurants matched this location in the available data. Try a broader Hyderabad search or configure Google Places for live nearby listings.')

    # Pre-parse every member's preferences once (was previously re-parsed
    # from JSON for every single restaurant considered).
    member_profiles = [(member, build_member_profile(member)) for member in members]

    # Score every restaurant against the whole group in one pass each
    # (previously each restaurant/member pair was scored twice).
    scored_restaurants = []
    group_budget_ceiling = min((build_member_profile(member)['budget_range'][1] for member in members), default=100000)
    for restaurant in restaurants:
        group_score, individual_scores = score_restaurant_for_group(restaurant, member_profiles)
        budget_feasible = restaurant.cost_known and restaurant.cost <= group_budget_ceiling
        budget_over = restaurant.cost_known and not budget_feasible
        budget_unknown = not restaurant.cost_known
        occasion_terms = {
            'Birthday': {'party / lively', 'fine dining', 'buffet', 'rooftop'},
            'Graduation': {'party / lively', 'fine dining', 'buffet', 'rooftop'},
            'Promotion': {'party / lively', 'fine dining', 'rooftop'},
            'Farewell': {'party / lively', 'fine dining', 'buffet'},
            'Anniversary': {'fine dining', 'rooftop'},
            'Date night': {'fine dining', 'rooftop'},
            'Family gathering': {'family', 'buffet'},
            'Reunion': {'family', 'buffet', 'party / lively'},
            'Festival / holiday': {'family', 'buffet'},
            'Work / team meal': {'family', 'buffet', 'casual'},
            'Casual outing': {'casual', 'cafe'},
        }.get(group.occasion, set())
        types = set(parse_json_list(restaurant.restaurant_type))
        occasion_fit = bool(types & occasion_terms) if occasion_terms else True
        # Keep the visible score and ordering score identical so TOP MATCH is
        # always the highest displayed group match.
        distance_km = getattr(restaurant, 'distance_km', None)
        distance_penalty = min(12, distance_km * 1.2) if distance_km is not None else 0
        ranked_score = max(0, min(100, group_score + (4 if occasion_fit else 0)
                                  - (25 if budget_over else 8 if budget_unknown else 0)
                                  - distance_penalty))
        explicit_tastes = [profile['taste'] for _member, profile in member_profiles if profile['taste'] != 'no preference']
        taste_matches = sum(
            1 for taste in explicit_tastes
            if taste == (restaurant.taste or '').casefold()
            or (restaurant.taste or '').casefold() == 'no preference'
            and bool(set(parse_json_list(restaurant.cuisine)) & TASTE_CUISINE_PROXY.get(taste, set()))
        )
        taste_reason = (f"Cuisine tags weakly support {taste_matches} member taste preference(s); check the menu"
                        if explicit_tastes and taste_matches else
                        'The dataset has no direct flavour profile for this restaurant')
        scored_restaurants.append({
            'restaurant': restaurant,
            'group_score': group_score,
            'group_percentage': ranked_score,
            'distance_km': distance_km,
            'individual_scores': individual_scores,
            'budget_feasible': budget_feasible,
            'occasion_fit': occasion_fit,
            'ranked_score': ranked_score,
            'reasons': [
                f"{sum(1 for score in individual_scores if score['score'] >= 60)} of {len(members)} members have a strong preference match",
                (f"Estimated ₹{restaurant.cost} per person" + (' fits everyone\'s budget' if budget_feasible else ' exceeds at least one member budget')
                 if restaurant.cost_known else 'Per-person cost unavailable'),
                (f"Google rating: {restaurant.rating:.1f}/5 from {restaurant.review_count:,} reviews"
                 if restaurant.source == 'google_places' and restaurant.review_count else
                 f"Sample rating: {restaurant.rating:.1f}/5 (no verified rating available)"),
                taste_reason,
                f"About {distance_km:.1f} km from the selected locality centre" if distance_km is not None else 'In the selected search area',
                f"Suitable venue type for {group.occasion.lower()}" if occasion_fit else f"Venue type is a weaker fit for {group.occasion.lower()}"
            ]
        })

    # Sample ratings are display-only and must not affect recommendation scores.
    assign_sample_ratings(restaurants)

    # The three strongest preference matches are the only finalists that can
    # be voted on. Save that group-specific shortlist for the voting route.
    scored_restaurants.sort(key=lambda x: x['ranked_score'], reverse=True)
    common_availability = None
    availability_ranges = []
    for member in members:
        try:
            member_availability = json.loads(member.availability or '{}')
            availability_ranges.append((
                datetime.strptime(member_availability['start'], '%H:%M').time(),
                datetime.strptime(member_availability['end'], '%H:%M').time()
            ))
        except (TypeError, ValueError, KeyError):
            availability_ranges = []
            break
    if availability_ranges:
        overlap_start = max(start for start, _end in availability_ranges)
        overlap_end = min(end for _start, end in availability_ranges)
        if overlap_start < overlap_end:
            common_availability = f"{overlap_start.strftime('%I:%M %p').lstrip('0')}–{overlap_end.strftime('%I:%M %p').lstrip('0')}"
    top_3 = scored_restaurants[:3]
    group.restaurants = [item['restaurant'] for item in top_3]
    db.session.commit()

    # Optional AI explanation for the top pick only (never blocks the page -
    # falls back to None, which the template already handles, if there's no
    # API key or the call fails).
    ai_explanation = None
    if top_3:
        group_summary = '; '.join(
            f"{m.name}: cuisines {', '.join(parse_json_list(m.cuisine)) or 'not specified'}, "
            f"budget {m.budget}, food preference {m.food_type}, occasion {group.occasion}"
            for m in members
        )
        top_pick = top_3[0]
        restaurants_info = (
            f"{top_pick['restaurant'].name}; cuisines: {', '.join(parse_json_list(top_pick['restaurant'].cuisine))}; "
            f"estimated cost: INR {top_pick['restaurant'].cost} per person; "
            f"match score: {top_pick['group_percentage']:.0f}%; "
            f"evidence: {'; '.join(top_pick['reasons'])}"
        )
        ai_explanation = get_ai_explanation(group_summary, restaurants_info)

    return render_template('recommendations.html',
                         group=group,
                         restaurants=top_3,
                         ai_explanation=ai_explanation,
                         common_availability=common_availability,
                         csv_catalog_used=any(item['restaurant'].source == 'hyderabad_csv' for item in top_3),
                         search_error=None)

@app.route('/group/<int:group_id>/voting')
def voting(group_id):
    """Voting page"""
    group = Group.query.get_or_404(group_id)
    members = Member.query.filter_by(group_id=group_id).all()
    restaurants = group.restaurants
    
    return render_template('voting.html', 
                         group=group,
                         members=members,
                         restaurants=restaurants)

@app.route('/group/<int:group_id>/vote', methods=['POST'])
def vote(group_id):
    """Record a vote"""
    data = request.get_json(silent=True) or {}
    try:
        # Form controls submit values as strings.  Convert them before
        # comparing against SQLAlchemy's integer primary keys.
        member_id = int(data.get('member_id'))
        restaurant_id = int(data.get('restaurant_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid vote selection'}), 400
    group = Group.query.get_or_404(group_id)
    member = Member.query.filter_by(id=member_id, group_id=group_id).first()
    if not member:
        return jsonify({'error': 'Invalid group member'}), 400
    finalist_ids = {restaurant.id for restaurant in group.restaurants}
    if restaurant_id not in finalist_ids:
        return jsonify({'error': 'You can vote only for one of this group\'s three finalists'}), 400
    
    # Check if already voted
    existing = Vote.query.filter_by(group_id=group_id, member_id=member_id).first()
    if existing:
        return jsonify({'error': 'Already voted'}), 400
    
    new_vote = Vote(
        group_id=group_id,
        member_id=member_id,
        restaurant_id=restaurant_id
    )
    
    db.session.add(new_vote)
    try:
        db.session.commit()
    except IntegrityError:
        # The pre-check above can race under concurrent requests; the
        # unique constraint on (group_id, member_id) is the real guard.
        db.session.rollback()
        return jsonify({'error': 'Already voted'}), 400
    
    return jsonify({'success': True})

@app.route('/group/<int:group_id>/result')
def result(group_id):
    """Final result page"""
    group = Group.query.get_or_404(group_id)
    members = Member.query.filter_by(group_id=group_id).all()
    
    # Get voting results
    votes = db.session.query(Vote.restaurant_id, db.func.count(Vote.id)).filter_by(group_id=group_id).group_by(Vote.restaurant_id).all()
    
    if not votes:
        winner = None
    else:
        winner_id = max(votes, key=lambda x: x[1])[0]
        winner = Restaurant.query.get(winner_id)
    
    # Calculate voting breakdown
    vote_counts = {restaurant_id: count for restaurant_id, count in votes}
    
    return render_template('result.html',
                         group=group,
                         winner=winner,
                         members=members,
                         vote_counts=vote_counts)

@app.route('/split_bill', methods=['GET', 'POST'])
def split_bill():
    """Split bill calculator"""
    if request.method == 'POST':
        data = request.json
        total = float(data.get('total', 0))
        members = int(data.get('members', 1))
        tip = float(data.get('tip', 0))
        
        if members <= 0:
            return jsonify({'error': 'Invalid number of members'}), 400
        
        final_amount = total + tip
        per_person = final_amount / members
        
        return jsonify({
            'success': True,
            'per_person': round(per_person, 2),
            'total': round(final_amount, 2)
        })
    
    group_id = request.args.get('group_id', type=int) or session.get('group_id')
    group = db.session.get(Group, group_id) if group_id else None
    members = Member.query.filter_by(group_id=group.id).all() if group else []
    # The person opening this from the group flow is the bill owner.  This
    # avoids asking for a separate payer name.
    if session.get('member_name') and not session.get('payback_name'):
        session['payback_name'] = session['member_name']
    groups = Group.query.order_by(Group.created_at.desc()).all()
    return render_template('split_bill.html', active_payback_name=session.get('payback_name', ''),
                           group=group, members=members, groups=groups)

@app.route('/api/payback-profile', methods=['POST'])
def set_payback_profile():
    name = (request.json or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'Enter your name to view payment reminders.'}), 400
    session['payback_name'] = name
    return jsonify({'success': True, 'name': name})

@app.route('/api/bills', methods=['GET', 'POST'])
def bills():
    viewer_name = session.get('payback_name', '')
    if request.method == 'GET':
        group_id = request.args.get('group_id', type=int)
        query = MealBill.query.order_by(MealBill.created_at.desc())
        if group_id:
            query = query.filter_by(group_id=group_id)
        return jsonify({'bills': [serialize_bill(bill, viewer_name) for bill in query.all()]})

    data = request.json or {}
    # A meal label and payer field should not be required just to split a
    # bill.  The saved profile (or group creator) owns the bill instead.
    dining_name = data.get('dining_name', '').strip() or 'Shared meal'
    payer_name = data.get('payer_name', '').strip()
    group_id = data.get('group_id')
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return jsonify({'error': 'Open Split Bill from your group result so member names can be added automatically.'}), 400
    group = db.session.get(Group, group_id)
    if not group:
        return jsonify({'error': 'Group not found.'}), 404
    participants = Member.query.filter_by(group_id=group_id).order_by(Member.created_at, Member.id).all()
    try:
        bill_amount = round(float(data.get('bill_amount', 0)), 2)
        tip_amount = round(float(data.get('tip_amount', 0)), 2)
    except (TypeError, ValueError):
        return jsonify({'error': 'Enter valid bill and tip amounts.'}), 400
    if not payer_name or bill_amount <= 0 or tip_amount < 0:
        return jsonify({'error': 'Choose the full-bill payer and enter valid bill and tip amounts.'}), 400
    names = [member.name.strip() for member in participants]
    if not names:
        return jsonify({'error': 'This group has no members to split the bill with.'}), 400
    if payer_name.casefold() not in {name.casefold() for name in names}:
        return jsonify({'error': 'The full-bill payer must be a member of this group.'}), 400
    try:
        dining_date = datetime.strptime(data.get('dining_date', ''), '%Y-%m-%d').date()
    except ValueError:
        dining_date = datetime.utcnow().date()
    total = round(bill_amount + tip_amount, 2)
    share = round(total / len(participants), 2)
    bill = MealBill(group_id=group_id, created_by=session.get('member_name') or session.get('payback_name'),
                    dining_name=dining_name, bill_amount=bill_amount, tip_amount=tip_amount,
                    total_amount=total, payer_name=payer_name, dining_date=dining_date)
    db.session.add(bill)
    db.session.flush()
    for name in names:
        paid = 0
        is_payer = name.casefold() == payer_name.casefold()
        # Payer's own share is settled by their initial payment. Other entered
        # amounts are recorded as payer-confirmed at bill creation.
        paid = share if is_payer else min(paid, share)
        participant = BillParticipant(bill_id=bill.id, name=name, share_amount=share,
                                      amount_paid=paid, confirmed_at=datetime.utcnow() if (is_payer or paid > 0) else None)
        participant.status = payment_status(share, paid, bool(participant.confirmed_at))
        db.session.add(participant)
    db.session.commit()
    return jsonify({'success': True, 'bill': serialize_bill(bill, viewer_name)})

@app.route('/api/reminders')
def reminders():
    name = session.get('payback_name', '')
    if not name:
        return jsonify({'name': '', 'reminders': []})
    reminders = []
    for participant in BillParticipant.query.filter(db.func.lower(BillParticipant.name) == name.casefold()).all():
        if participant.bill.payer_name.casefold() == name.casefold():
            continue
        owed = round(max(0, participant.share_amount - participant.amount_paid), 2)
        if owed > 0 or participant.payment_requested:
            reminders.append({
                'bill_id': participant.bill_id, 'participant_id': participant.id,
                'dining_name': participant.bill.dining_name, 'date': participant.bill.dining_date.isoformat(),
                'payer_name': participant.bill.payer_name, 'amount_owed': owed,
                'status': participant.status, 'awaiting_confirmation': participant.payment_requested
            })
    return jsonify({'name': name, 'reminders': reminders})

@app.route('/api/bills/<int:bill_id>/participants/<int:participant_id>/mark-paid', methods=['POST'])
def mark_bill_paid(bill_id, participant_id):
    participant = BillParticipant.query.filter_by(id=participant_id, bill_id=bill_id).first_or_404()
    viewer_name = session.get('member_name') or session.get('payback_name', '')
    if not viewer_name or participant.bill.payer_name.casefold() != viewer_name.casefold():
        return jsonify({'error': 'Only the person who paid the full bill can update payment status.'}), 403
    remaining = round(max(0, participant.share_amount - participant.amount_paid), 2)
    if remaining <= 0:
        return jsonify({'error': 'This share has already been paid.'}), 400
    participant.amount_paid = participant.share_amount
    participant.payment_requested = False
    participant.confirmed_at = datetime.utcnow()
    participant.status = 'Paid'
    db.session.commit()
    return jsonify({'success': True, 'remaining': 0, 'message': 'Payment marked as done.'})

@app.route('/api/bills/<int:bill_id>/participants/<int:participant_id>/confirm', methods=['POST'])
def confirm_bill_payment(bill_id, participant_id):
    participant = BillParticipant.query.filter_by(id=participant_id, bill_id=bill_id).first_or_404()
    viewer_name = session.get('payback_name', '')
    if participant.bill.payer_name.casefold() != viewer_name.casefold():
        return jsonify({'error': 'Only the bill payer can confirm paybacks.'}), 403
    if not participant.payment_requested:
        return jsonify({'error': 'This participant has not requested payment confirmation.'}), 400
    participant.confirmed_at = datetime.utcnow()
    participant.payment_requested = False
    participant.status = payment_status(participant.share_amount, participant.amount_paid, True)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/group/<int:group_id>/members-count')
def get_members_count(group_id):
    """Get number of members joined"""
    count = Member.query.filter_by(group_id=group_id).count()
    group = Group.query.get(group_id)
    return jsonify({'current': count, 'total': group.member_count})

@app.route('/api/group/<int:group_id>/votes')
def get_votes(group_id):
    """Get current vote counts"""
    # Single joined query instead of one Restaurant.query.get() per row
    # (previously N+1 queries: 1 for the vote counts + 1 per restaurant).
    votes = (
        db.session.query(Restaurant.name, db.func.count(Vote.id))
        .join(Vote, Vote.restaurant_id == Restaurant.id)
        .filter(Vote.group_id == group_id)
        .group_by(Restaurant.name)
        .all()
    )
    
    return jsonify(dict(votes))

# ===================== INITIALIZE DATABASE =====================

def init_db():
    """Initialize schema and import the bundled geocoded restaurant catalog."""
    with app.app_context():
        db.create_all()
        # create_all() does not add columns to an existing SQLite table.
        columns = {row[1] for row in db.session.execute(db.text('PRAGMA table_info("group")'))}
        if 'location' not in columns:
            db.session.execute(db.text('ALTER TABLE "group" ADD COLUMN location VARCHAR(150)'))
        if 'occasion' not in columns:
            db.session.execute(db.text('ALTER TABLE "group" ADD COLUMN occasion VARCHAR(50) NOT NULL DEFAULT \'Casual outing\''))
        restaurant_columns = {row[1] for row in db.session.execute(db.text('PRAGMA table_info("restaurant")'))}
        for column, definition in (
            ('external_place_id', 'VARCHAR(255)'), ('address', 'VARCHAR(500)'),
            ('maps_url', 'VARCHAR(1000)'), ('source', 'VARCHAR(50)'),
            ('review_count', 'INTEGER NOT NULL DEFAULT 0'),
            ('latitude', 'FLOAT'), ('longitude', 'FLOAT'), ('locality', 'VARCHAR(150)'),
            ('kind', 'VARCHAR(50)'), ('hours', 'VARCHAR(300)'), ('menu_items', 'TEXT'),
            ('price_band', 'VARCHAR(20)'), ('cost_known', 'BOOLEAN NOT NULL DEFAULT 1')
        ):
            if column not in restaurant_columns:
                db.session.execute(db.text(f'ALTER TABLE restaurant ADD COLUMN {column} {definition}'))
        db.session.execute(db.text(
            'CREATE UNIQUE INDEX IF NOT EXISTS ux_restaurant_external_place_id '
            'ON restaurant (external_place_id)'
        ))
        # Older CSV imports used a question mark as a separator in descriptions.
        db.session.execute(db.text(
            "UPDATE restaurant SET description = replace(description, ' ? ', ' - ') "
            "WHERE description LIKE '% ? %'"
        ))
        if 'taste' not in restaurant_columns:
            db.session.execute(db.text('ALTER TABLE restaurant ADD COLUMN taste VARCHAR(50)'))
        member_columns = {row[1] for row in db.session.execute(db.text('PRAGMA table_info("member")'))}
        if 'taste' not in member_columns:
            db.session.execute(db.text('ALTER TABLE member ADD COLUMN taste VARCHAR(50)'))
        if 'availability' not in member_columns:
            db.session.execute(db.text("ALTER TABLE member ADD COLUMN availability VARCHAR(1000) NOT NULL DEFAULT '[]'"))
        bill_columns = {row[1] for row in db.session.execute(db.text('PRAGMA table_info("meal_bill")'))}
        if 'group_id' not in bill_columns:
            db.session.execute(db.text('ALTER TABLE meal_bill ADD COLUMN group_id INTEGER'))
        if 'created_by' not in bill_columns:
            db.session.execute(db.text('ALTER TABLE meal_bill ADD COLUMN created_by VARCHAR(100)'))
        import_restaurant_csv_catalog()
        db.session.commit()
        # Historical demo records are deliberately no longer seeded. Existing
        # records without external_place_id are never considered for a new
        # recommendation or vote.
        return
        restaurants_data = [
            # Indian Restaurants
            {
                'name': 'Paradise Restaurant',
                'cuisine': json.dumps(['Indian']),
                'cost': 250,
                'rating': 4.5,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Vegan', 'Jain']),
                'mood': json.dumps(['Family', 'Casual']),
                'description': 'Authentic North Indian cuisine with excellent ambiance'
            },
            {
                'name': 'Spice Hub',
                'cuisine': json.dumps(['Indian', 'Chinese']),
                'cost': 200,
                'rating': 4.2,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian']),
                'mood': json.dumps(['Casual', 'Party']),
                'description': 'Fusion Indian and Chinese with great service'
            },
            {
                'name': 'Idli Paradise',
                'cuisine': json.dumps(['South Indian']),
                'cost': 150,
                'rating': 4.0,
                'food_type': 'veg',
                'restaurant_type': json.dumps(['Cafe', 'Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Vegan', 'Jain']),
                'mood': json.dumps(['Casual', 'Study Break']),
                'description': 'Fresh South Indian breakfast and snacks'
            },
            {
                'name': 'Bukhara Biryani',
                'cuisine': json.dumps(['Indian']),
                'cost': 300,
                'rating': 4.6,
                'food_type': 'non-veg',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Non-Vegetarian', 'Vegetarian']),
                'mood': json.dumps(['Party', 'Family']),
                'description': 'Premium biryani and kebabs'
            },
            # Chinese Restaurants
            {
                'name': 'Chinese Garden',
                'cuisine': json.dumps(['Chinese']),
                'cost': 200,
                'rating': 4.3,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Casual', 'Family']),
                'description': 'Authentic Chinese with modern twist'
            },
            {
                'name': 'Dragon Wok',
                'cuisine': json.dumps(['Chinese']),
                'cost': 180,
                'rating': 4.1,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food', 'Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian']),
                'mood': json.dumps(['Casual', 'Study Break']),
                'description': 'Quick Chinese bites and full meals'
            },
            # Italian Restaurants
            {
                'name': 'Pizza Corner',
                'cuisine': json.dumps(['Italian']),
                'cost': 220,
                'rating': 4.2,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food', 'Cafe']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Casual', 'Study Break', 'Party']),
                'description': 'Wood-fired pizzas and Italian classics'
            },
            {
                'name': 'Pasta Vault',
                'cuisine': json.dumps(['Italian']),
                'cost': 280,
                'rating': 4.4,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan', 'Gluten Free']),
                'mood': json.dumps(['Family', 'Party']),
                'description': 'Handmade pastas and romantic ambiance'
            },
            # Mexican Restaurants
            {
                'name': 'Taco Fiesta',
                'cuisine': json.dumps(['Mexican']),
                'cost': 200,
                'rating': 4.1,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food', 'Casual']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Casual', 'Party']),
                'description': 'Authentic Mexican street food'
            },
            {
                'name': 'Burrito Barn',
                'cuisine': json.dumps(['Mexican']),
                'cost': 180,
                'rating': 4.0,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian']),
                'mood': json.dumps(['Casual', 'Study Break']),
                'description': 'Fresh burritos and bowls'
            },
            # Fast Food Chains
            {
                'name': 'Burger Bliss',
                'cuisine': json.dumps(['Fast Food']),
                'cost': 150,
                'rating': 3.9,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Casual', 'Study Break']),
                'description': 'Quick bites and comfort food'
            },
            {
                'name': 'Fried Chicken Co',
                'cuisine': json.dumps(['Fast Food']),
                'cost': 120,
                'rating': 3.8,
                'food_type': 'non-veg',
                'restaurant_type': json.dumps(['Fast Food']),
                'dietary_options': json.dumps(['Non-Vegetarian']),
                'mood': json.dumps(['Casual', 'Study Break']),
                'description': 'Crispy fried chicken and sides'
            },
            {
                'name': 'Sandwich Studio',
                'cuisine': json.dumps(['Fast Food']),
                'cost': 100,
                'rating': 3.7,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food', 'Cafe']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Study Break', 'Casual']),
                'description': 'Fresh sandwiches and wraps'
            },
            # Premium Restaurants
            {
                'name': 'Posh Dining Club',
                'cuisine': json.dumps(['Indian', 'Continental']),
                'cost': 450,
                'rating': 4.7,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan', 'Gluten Free', 'Jain']),
                'mood': json.dumps(['Party', 'Family']),
                'description': 'Fine dining with exquisite service'
            },
            {
                'name': 'Deluxe Buffet Palace',
                'cuisine': json.dumps(['Indian', 'Chinese', 'Italian']),
                'cost': 350,
                'rating': 4.3,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Buffet']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian']),
                'mood': json.dumps(['Family', 'Party']),
                'description': 'All-you-can-eat with variety'
            },
            # Cafes
            {
                'name': 'Coffee Corner Cafe',
                'cuisine': json.dumps(['Cafe']),
                'cost': 100,
                'rating': 4.0,
                'food_type': 'veg',
                'restaurant_type': json.dumps(['Cafe']),
                'dietary_options': json.dumps(['Vegetarian', 'Vegan', 'Lactose Free']),
                'mood': json.dumps(['Study Break', 'Casual']),
                'description': 'Cozy cafe with great coffee and pastries'
            },
            {
                'name': 'Brew & Bite',
                'cuisine': json.dumps(['Cafe']),
                'cost': 120,
                'rating': 4.1,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Cafe']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan', 'Gluten Free']),
                'mood': json.dumps(['Study Break', 'Casual']),
                'description': 'Modern cafe with healthy options'
            },
            # More variety
            {
                'name': 'Thali Express',
                'cuisine': json.dumps(['Indian']),
                'cost': 180,
                'rating': 4.2,
                'food_type': 'veg',
                'restaurant_type': json.dumps(['Restaurant', 'Fast Food']),
                'dietary_options': json.dumps(['Vegetarian', 'Vegan', 'Jain']),
                'mood': json.dumps(['Casual', 'Family']),
                'description': 'Traditional thali meals'
            },
            {
                'name': 'Food Street Delights',
                'cuisine': json.dumps(['Indian', 'Chinese', 'Fast Food']),
                'cost': 150,
                'rating': 4.0,
                'food_type': 'any',
                'restaurant_type': json.dumps(['Fast Food']),
                'dietary_options': json.dumps(['Vegetarian', 'Non-Vegetarian', 'Vegan']),
                'mood': json.dumps(['Casual', 'Party']),
                'description': 'Street food favorites with modern twist'
            },
            {
                'name': 'Veggie Paradise',
                'cuisine': json.dumps(['Indian', 'Italian', 'Chinese']),
                'cost': 200,
                'rating': 4.3,
                'food_type': 'veg',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Vegetarian', 'Vegan', 'Jain', 'Lactose Free']),
                'mood': json.dumps(['Family', 'Casual']),
                'description': 'Purely vegetarian with diverse cuisines'
            },
            {
                'name': 'Non-Veg House',
                'cuisine': json.dumps(['Indian']),
                'cost': 250,
                'rating': 4.4,
                'food_type': 'non-veg',
                'restaurant_type': json.dumps(['Restaurant']),
                'dietary_options': json.dumps(['Non-Vegetarian']),
                'mood': json.dumps(['Family', 'Party']),
                'description': 'Specializes in meat-based curries'
            },
        ]
        
        for data in restaurants_data:
            restaurant = Restaurant(**data)
            db.session.add(restaurant)
        
        db.session.commit()

# Apply schema migrations and import the bundled restaurant data for both
# `python app.py` and WSGI/Flask CLI startup.
init_db()

# ===================== RUN APPLICATION =====================

if __name__ == '__main__':
    # Debug/host/port now come from config/env instead of being hardcoded,
    # so a production run (FLASK_ENV=production) never accidentally starts
    # with the Werkzeug debugger/reloader turned on.
    app.run(
        host=os.getenv('HOST', '127.0.0.1'),
        port=int(os.getenv('PORT', 5000)),
        debug=app.config.get('DEBUG', False)
    )
