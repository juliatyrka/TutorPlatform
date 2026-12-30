-- 0. Tabela użytkowników (musi istnieć przed modelami odczytu)
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    role VARCHAR(20) NOT NULL CHECK (role IN ('student', 'teacher')),
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 1. Tabela zdarzeń (Event Store)
CREATE TABLE IF NOT EXISTS events (
    id SERIAL PRIMARY KEY,
    aggregate_id INT NOT NULL,
    aggregate_type VARCHAR(50) NOT NULL,
    event_type VARCHAR(50) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_events_aggregate ON events(aggregate_id, aggregate_type);

-- 2. Modele odczytu (Read Models)
CREATE TABLE IF NOT EXISTS read_model_wallets (
    user_id INT PRIMARY KEY REFERENCES users(id),
    balance DECIMAL(10,2) DEFAULT 0.00,
    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS read_model_schedule (
    lesson_id INT PRIMARY KEY,
    teacher_id INT NOT NULL REFERENCES users(id),
    student_id INT REFERENCES users(id),
    lesson_time TIMESTAMP NOT NULL,
    cost DECIMAL(10,2) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'SCHEDULED',
    is_reviewed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS read_model_teacher_profiles (
    teacher_id INT PRIMARY KEY REFERENCES users(id),
    specializations TEXT[] DEFAULT '{}',
    average_rating DECIMAL(3,2) DEFAULT 0.00,
    review_count INT DEFAULT 0,
    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS read_model_reviews (
    review_id SERIAL PRIMARY KEY,
    lesson_id INT REFERENCES read_model_schedule(lesson_id),
    teacher_id INT REFERENCES users(id),
    student_id INT REFERENCES users(id),
    rating INT CHECK (rating BETWEEN 1 AND 5),
    comment TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. Wyzwalacz Portfela
CREATE OR REPLACE FUNCTION update_wallet_read_model()
RETURNS TRIGGER AS $$
DECLARE
    v_amount DECIMAL(10,2);
BEGIN
    IF NEW.aggregate_type = 'WALLET' THEN
        v_amount := (NEW.payload->>'amount')::NUMERIC;
        IF v_amount <= 0 THEN
            RAISE EXCEPTION 'Kwota operacji na portfelu musi być większa od 0';
        END IF;
        IF NEW.event_type = 'WALLET_TOPUP' THEN
            INSERT INTO read_model_wallets (user_id, balance, last_updated)
            VALUES (NEW.aggregate_id, v_amount, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO UPDATE SET
                balance = read_model_wallets.balance + EXCLUDED.balance,
                last_updated = CURRENT_TIMESTAMP;
        ELSIF NEW.event_type = 'LESSON_BOOKED' THEN
            UPDATE read_model_wallets
            SET balance = balance - v_amount, last_updated = CURRENT_TIMESTAMP
            WHERE user_id = NEW.aggregate_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_wallet_read_model ON events;
CREATE TRIGGER trg_update_wallet_read_model
AFTER INSERT ON events FOR EACH ROW EXECUTE FUNCTION update_wallet_read_model();

-- 4. Wyzwalacz Harmonogramu, Ocen i Profili
CREATE OR REPLACE FUNCTION update_schedule_and_profiles_read_model()
RETURNS TRIGGER AS $$
DECLARE
    v_rating INT;
    v_comment TEXT;
    v_teacher_id INT;
    v_student_id INT;
    v_spec TEXT;
BEGIN
    IF NEW.aggregate_type = 'LESSON' THEN

        IF NEW.event_type = 'LESSON_BOOKED' THEN
            INSERT INTO read_model_schedule (lesson_id, teacher_id, student_id, lesson_time, cost, status)
            VALUES (
                NEW.aggregate_id,
                (NEW.payload->>'teacher_id')::INT,
                (NEW.payload->>'student_id')::INT,
                (NEW.payload->>'lesson_time')::TIMESTAMP,
                (NEW.payload->>'cost')::NUMERIC,
                'SCHEDULED'
            );

        ELSIF NEW.event_type = 'LESSON_COMPLETED' THEN
            UPDATE read_model_schedule
            SET status = 'COMPLETED'
            WHERE lesson_id = NEW.aggregate_id;

        ELSIF NEW.event_type = 'LESSON_REVIEWED' THEN
            v_rating := (NEW.payload->>'rating')::INT;
            v_comment := NEW.payload->>'comment';
            v_teacher_id := (NEW.payload->>'teacher_id')::INT;
            v_student_id := (NEW.payload->>'student_id')::INT;

            UPDATE read_model_schedule
            SET is_reviewed = TRUE
            WHERE lesson_id = NEW.aggregate_id;

            INSERT INTO read_model_reviews (lesson_id, teacher_id, student_id, rating, comment)
            VALUES (NEW.aggregate_id, v_teacher_id, v_student_id, v_rating, v_comment);

            -- Zapewnienie istnienia profilu nauczyciela przed aktualizacją ocen
            INSERT INTO read_model_teacher_profiles (teacher_id)
            VALUES (v_teacher_id)
            ON CONFLICT (teacher_id) DO NOTHING;

            UPDATE read_model_teacher_profiles
            SET average_rating = (
                    SELECT ROUND(AVG(rating), 2)
                    FROM read_model_reviews
                    WHERE teacher_id = v_teacher_id
                ),
                review_count = (
                    SELECT COUNT(*)
                    FROM read_model_reviews
                    WHERE teacher_id = v_teacher_id
                ),
                last_updated = CURRENT_TIMESTAMP
            WHERE teacher_id = v_teacher_id;
        END IF;

    ELSIF NEW.aggregate_type = 'TEACHER' THEN
        IF NEW.event_type = 'SPECIALIZATION_ADDED' THEN
            v_spec := NEW.payload->>'specialization';

            INSERT INTO read_model_teacher_profiles (teacher_id, specializations)
            VALUES (NEW.aggregate_id, ARRAY[v_spec])
            ON CONFLICT (teacher_id)
            DO UPDATE SET
                specializations = array_append(read_model_teacher_profiles.specializations, v_spec),
                last_updated = CURRENT_TIMESTAMP
            WHERE NOT (v_spec = ANY(read_model_teacher_profiles.specializations));
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_schedule_and_profiles ON events;
CREATE TRIGGER trg_update_schedule_and_profiles
AFTER INSERT ON events FOR EACH ROW EXECUTE FUNCTION update_schedule_and_profiles_read_model();