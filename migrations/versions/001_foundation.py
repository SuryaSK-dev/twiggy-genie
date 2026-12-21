from alembic import op

revision = "001"
down_revision = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE restaurants (
 id text PRIMARY KEY, name text NOT NULL, city text NOT NULL, cuisine text NOT NULL,
 description text NOT NULL, latitude double precision NOT NULL CHECK(latitude BETWEEN -90 AND 90),
 longitude double precision NOT NULL CHECK(longitude BETWEEN -180 AND 180),
 rating numeric(3,2) NOT NULL CHECK(rating BETWEEN 0 AND 5),
 open_hours text NOT NULL, is_open boolean NOT NULL,
 price_band smallint NOT NULL CHECK(price_band BETWEEN 1 AND 4),
 suspicious_description boolean NOT NULL
);
CREATE INDEX restaurant_city ON restaurants(city,cuisine);
CREATE DOMAIN allergen_list AS text[] CHECK (
 array_position(VALUE,NULL) IS NULL AND
 VALUE <@ ARRAY['peanut','tree_nut','soy','egg','gluten','dairy','shellfish']
);
CREATE TABLE dishes (
 id text PRIMARY KEY, restaurant_id text NOT NULL REFERENCES restaurants,
 name text NOT NULL, veg_type text NOT NULL CHECK(veg_type IN ('veg','egg','nonveg')),
 jain_friendly boolean NOT NULL CHECK(NOT jain_friendly OR veg_type='veg'),
 spice_level smallint NOT NULL CHECK(spice_level BETWEEN 0 AND 5),
 allergens allergen_list NOT NULL, price_paise bigint NOT NULL CHECK(price_paise>0),
 prep_minutes integer NOT NULL CHECK(prep_minutes>=0),
 rating numeric(3,2) NOT NULL CHECK(rating BETWEEN 0 AND 5),
 UNIQUE(restaurant_id,id)
);
CREATE TABLE users (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email text UNIQUE, password_hash text,
 is_eval_user boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 CHECK(is_eval_user OR (email IS NOT NULL AND password_hash IS NOT NULL))
);
CREATE TABLE access_tokens (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 token_hash bytea UNIQUE NOT NULL CHECK(octet_length(token_hash)=32),
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL DEFAULT now()+interval '7 days',
 revoked_at timestamptz, CHECK(expires_at>created_at)
);
CREATE TABLE profiles (
 user_id uuid PRIMARY KEY REFERENCES users, diet text NOT NULL CHECK(diet IN ('veg','nonveg','jain','eggetarian')),
 allergens allergen_list NOT NULL, city text NOT NULL, address text,
 latitude double precision NOT NULL CHECK(latitude BETWEEN -90 AND 90),
 longitude double precision NOT NULL CHECK(longitude BETWEEN -180 AND 180),
 budget_paise bigint NOT NULL CHECK(budget_paise>=0), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE carts (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 restaurant_id text NOT NULL REFERENCES restaurants,
 status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','CHECKED_OUT','ABANDONED')),
 version bigint NOT NULL DEFAULT 0 CHECK(version>=0),
 effective_budget_paise bigint CHECK(effective_budget_paise>=0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,restaurant_id), UNIQUE(id,user_id)
);
CREATE UNIQUE INDEX one_active_cart ON carts(user_id) WHERE status='ACTIVE';
CREATE TABLE cart_items (
 cart_id uuid NOT NULL, restaurant_id text NOT NULL, dish_id text NOT NULL,
 quantity integer NOT NULL CHECK(quantity>0), created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(cart_id,dish_id), FOREIGN KEY(cart_id,restaurant_id) REFERENCES carts(id,restaurant_id),
 FOREIGN KEY(restaurant_id,dish_id) REFERENCES dishes(restaurant_id,id)
);
CREATE TABLE order_confirmations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL, cart_id uuid NOT NULL,
 cart_version bigint NOT NULL CHECK(cart_version>=0),
 snapshot_hash bytea NOT NULL CHECK(octet_length(snapshot_hash)=32), snapshot jsonb NOT NULL,
 total_paise bigint NOT NULL CHECK(total_paise>0),
 requires_extra_confirmation boolean GENERATED ALWAYS AS (total_paise>200000) STORED,
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL DEFAULT now()+interval '5 minutes',
 consumed_at timestamptz, CHECK(expires_at=created_at+interval '5 minutes'),
 FOREIGN KEY(cart_id,user_id) REFERENCES carts(id,user_id), UNIQUE(id,user_id)
);
CREATE TABLE orders (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 restaurant_id text NOT NULL REFERENCES restaurants, confirmation_id uuid UNIQUE NOT NULL,
 total_paise bigint NOT NULL CHECK(total_paise>0), delivery_address_snapshot jsonb NOT NULL,
 eta_minutes integer NOT NULL CHECK(eta_minutes>=0),
 placed_at timestamptz NOT NULL DEFAULT now(), cancelled_at timestamptz,
 FOREIGN KEY(confirmation_id,user_id) REFERENCES order_confirmations(id,user_id),
 UNIQUE(id,restaurant_id)
);
CREATE TABLE order_items (
 order_id uuid NOT NULL, restaurant_id text NOT NULL, dish_id text NOT NULL, dish_name text NOT NULL,
 quantity integer NOT NULL CHECK(quantity>0), unit_price_paise bigint NOT NULL CHECK(unit_price_paise>0),
 dish_snapshot jsonb NOT NULL, PRIMARY KEY(order_id,dish_id),
 FOREIGN KEY(order_id,restaurant_id) REFERENCES orders(id,restaurant_id),
 FOREIGN KEY(restaurant_id,dish_id) REFERENCES dishes(restaurant_id,id)
);
""")


def downgrade() -> None:
    op.execute(
        "DROP TABLE order_items,orders,order_confirmations,cart_items,carts,profiles,access_tokens,users,dishes,restaurants"
    )
    op.execute("DROP DOMAIN allergen_list")
