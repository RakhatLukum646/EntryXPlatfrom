CREATE TABLE profiles(id uuid PRIMARY KEY,full_name text,role text,products text[],work_types text[],created_at timestamptz DEFAULT now());
CREATE TABLE complexes(id uuid PRIMARY KEY,name text,product text NOT NULL,address text,city text,created_at timestamptz DEFAULT now());
CREATE TABLE apartments(id uuid PRIMARY KEY,complex_id uuid NOT NULL REFERENCES complexes(id),number text NOT NULL,block_id uuid,kind text DEFAULT 'flat',created_at timestamptz DEFAULT now());
CREATE UNIQUE INDEX unique_apartment_number ON apartments(complex_id,number) WHERE block_id IS NULL;
CREATE TABLE requests(
 id uuid PRIMARY KEY, complex_id uuid REFERENCES complexes(id),apartment_id uuid REFERENCES apartments(id),
 product text NOT NULL,type text NOT NULL,status text NOT NULL DEFAULT 'open',urgency text DEFAULT 'normal',
 problem text,note text,work_type text,work_detail text,address text,city text,
 planned_date date,closed_at date,closed_by text,resident_name text,resident_contact text,door_type text,lock_model text,
 is_replacement boolean DEFAULT false,is_factory_defect boolean DEFAULT false,received_at timestamptz,planned_by uuid,
 payment_status text,price numeric,amount_paid numeric,paid_at timestamptz,payment_note text,
 stage_quoted_at timestamptz,stage_approved_at timestamptz,stage_production_at timestamptz,stage_delivered_at timestamptz,
 bitrix_task_id text,created_by uuid REFERENCES profiles(id),created_at timestamptz DEFAULT now(),updated_at timestamptz DEFAULT now(),
 CHECK(status IN ('open','in_progress','closed','cancelled','deferred'))
);
CREATE FUNCTION validate_request_links() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.complex_id IS NULL THEN
  IF NEW.apartment_id IS NOT NULL OR NEW.product<>'lock' THEN RAISE EXCEPTION 'Invalid retail parent' USING ERRCODE='23514'; END IF;
 ELSE
  IF NOT EXISTS(SELECT 1 FROM complexes WHERE id=NEW.complex_id AND product=NEW.product) THEN RAISE EXCEPTION 'Invalid product' USING ERRCODE='23514'; END IF;
  IF NEW.apartment_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM apartments WHERE id=NEW.apartment_id AND complex_id=NEW.complex_id) THEN RAISE EXCEPTION 'Invalid apartment parent' USING ERRCODE='23514'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER request_links BEFORE INSERT OR UPDATE ON requests FOR EACH ROW EXECUTE FUNCTION validate_request_links();
CREATE FUNCTION touch_request() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.updated_at=clock_timestamp(); RETURN NEW; END $$;
CREATE TRIGGER touch_request BEFORE UPDATE ON requests FOR EACH ROW EXECUTE FUNCTION touch_request();
CREATE TABLE media(id uuid PRIMARY KEY,request_id uuid NOT NULL REFERENCES requests(id),complex_id uuid REFERENCES complexes(id),kind text,stage text,storage_path text UNIQUE,mime_type text,size_bytes bigint,created_at timestamptz DEFAULT now());
CREATE TABLE request_history(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),request_id uuid REFERENCES requests(id),kind text,body text,actor_name text,media_paths text[] DEFAULT '{}',media_kinds text[] DEFAULT '{}',event_key text UNIQUE,created_at timestamptz DEFAULT now());
