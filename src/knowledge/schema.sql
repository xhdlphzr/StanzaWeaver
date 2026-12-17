-- Copyright (c) 2026 xhdlphzr
-- SPDX-License-Identifier: MIT

CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    language TEXT NOT NULL,
    meaning TEXT DEFAULT '',
    syllables_json TEXT DEFAULT '[]',
    syllable_count INTEGER DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_words_language ON words(language);
CREATE INDEX IF NOT EXISTS idx_words_text ON words(text);
CREATE INDEX IF NOT EXISTS idx_words_syllable_count ON words(syllable_count);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS en_pron (
    word TEXT PRIMARY KEY,
    phones_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_en_pron_word ON en_pron(word);
