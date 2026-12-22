-- Reset-Links per E-Mail ändern nur das Passwort, die Zwei-Faktor-Anmeldung bleibt. Nur Links, die der
-- Betreiber auf der Kommandozeile erzeugt, setzen auch sie zurück (reset_totp = 1).
ALTER TABLE password_resets ADD COLUMN reset_totp INTEGER NOT NULL DEFAULT 0;
