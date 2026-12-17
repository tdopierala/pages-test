---
title: Rate limiting: algorytmy i wdrożenie
description: Fixed window, sliding window, token bucket i leaky bucket: jak działają, czym się różnią, który wybrać i jak przenieść limity na wiele serwerów z Redisem.
date: 2026-12-17
tags: api, algorytmy, backend, redis
kind: Własny artykuł
---

> [!info] O tym artykule
> Własne opracowanie tematu, ułożone według tych samych punktów co artykuł Rohita Lakhotii [„How Rate Limiting Works”](https://www.freecodecamp.org/news/how-rate-limiting-works-token-bucket-leaky-bucket-and-sliding-window-explained/) na freeCodeCamp. Tekst, przykłady i kod są napisane od nowa.

## Wymagania wstępne

- Podstawy HTTP: kody odpowiedzi, nagłówki.
- Czytanie prostego kodu w Pythonie (klasy, słowniki, `time`).
- Do sekcji produkcyjnej: ogólne pojęcie o Redisie (klucz–wartość w pamięci, współdzielony przez wiele procesów).

> [!tip] Nazewnictwo
> Nazw algorytmów nie tłumaczę na siłę. W polskich tekstach i rozmowach i tak mówi się „token bucket”, a nie „wiadro z żetonami”. Polskie odpowiedniki podaję tylko w nawiasach.

## Czym jest rate limiting

**Rate limiting** (ograniczanie liczby żądań) to zasada: *jeden klient może wykonać najwyżej N operacji w czasie T*. Wszystko ponad limit jest odrzucane, opóźniane albo kolejkowane.

Po co to robić:

| Cel | Przykład |
|---|---|
| Ochrona przed nadużyciami | Ktoś zgaduje hasła logowania 1000 razy na sekundę. |
| Ochrona przed przeciążeniem | Błędny skrypt klienta wpada w pętlę i zalewa API żądaniami. |
| Uczciwy podział zasobów | Jeden duży klient nie może zabrać całej przepustowości pozostałym. |
| Kontrola kosztów | Każde żądanie wywołuje płatne API (np. model AI, SMS, mapa). |
| Model biznesowy | Plan darmowy: 100 żądań/h, plan płatny: 10 000 żądań/h. |

Każdy limiter odpowiada na cztery pytania:

1. **Kogo liczymy?** Klucz limitu: adres IP, ID użytkownika, klucz API, organizacja, czasem para *użytkownik + endpoint*.
2. **Ile wolno?** Np. 100 żądań.
3. **W jakim czasie?** Np. na minutę.
4. **Co z nadmiarem?** Najczęściej odpowiedź `429 Too Many Requests`. Czasem kolejka albo spowolnienie.

Różnice między algorytmami sprowadzają się do tego, *jak dokładnie liczą czas* i *jak traktują nagłe skoki ruchu* (ang. *burst*).

> [!example] Wspólny interfejs
> Wszystkie przykłady poniżej mają tę samą metodę `allow(key, now=None) -> bool`. Parametr `now` pozwala podać czas ręcznie, co bardzo ułatwia testy. Domyślnie używany jest `time.monotonic()`, czyli zegar, który nie cofa się przy zmianie czasu systemowego.

## 1. Fixed window counter (stałe okno)

Najprostszy pomysł: dzielimy czas na równe okna (np. pełne minuty) i dla każdego klucza liczymy żądania w bieżącym oknie. Gdy licznik dojdzie do limitu, odrzucamy kolejne żądania aż do początku następnego okna.

```text
limit = 5 / minutę

12:00:00 ─────────────── 12:01:00 ─────────────── 12:02:00
  ✓ ✓ ✓ ✓ ✓ ✗ ✗           ✓ ✓ ✓
  licznik: 5 (pełny)       licznik: 3 (nowe okno, zerowanie)
```

```python
import time


class FixedWindowCounter:
    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window          # długość okna w sekundach
        self.counters = {}            # key -> (numer_okna, licznik)

    def allow(self, key, now=None) -> bool:
        now = time.monotonic() if now is None else now
        window_id = int(now // self.window)
        current_id, count = self.counters.get(key, (window_id, 0))
        if current_id != window_id:   # zaczęło się nowe okno
            count = 0
        if count >= self.limit:
            self.counters[key] = (window_id, count)
            return False
        self.counters[key] = (window_id, count + 1)
        return True
```

**Zalety:** jedna liczba na klucz, banalna implementacja, w Redisie wystarczą `INCR` i `EXPIRE`. Łatwo też wytłumaczyć limit klientowi („100 na minutę, licznik zeruje się o pełnej minucie”).

### Problem granicy okien

Fixed window ma jedną poważną wadę: licznik zeruje się skokowo, więc **na styku dwóch okien klient może wysłać prawie dwa razy więcej**, niż mówi limit.

```text
limit = 100 / minutę

            okno A                      okno B
12:00:00 ──────────── 12:00:59 │ 12:01:00 ──────────── 12:01:59
                      100 żądań│100 żądań
                         └──── 2 sekundy ────┘
                         200 żądań przepuszczonych
```

Oba okna osobno są w porządku (100 ≤ 100), ale w przedziale dwóch sekund serwer dostał 200 żądań. Jeśli limit chronił bazę danych przed przeciążeniem, to właśnie przestał. Kolejne algorytmy rozwiązują ten problem na różne sposoby.

> [!warning] Efekt stada
> Przy stałych oknach wielu klientów „czeka na pełną minutę” i rusza jednocześnie, gdy licznik się wyzeruje. Daje to regularne szczyty ruchu na początku każdego okna. Pomaga losowe przesunięcie początku okna dla każdego klucza (np. hash klucza modulo długość okna).

## 2. Sliding window (przesuwne okno)

Zamiast pytać „ile żądań było *w tej minucie zegarowej*?”, pytamy „ile żądań było *w ostatnich 60 sekundach*?”. Okno przesuwa się razem z czasem, więc nie ma skokowego zerowania. Są dwie popularne odmiany.

### Sliding window log (dziennik żądań)

Dla każdego klucza zapisujemy znacznik czasu każdego przepuszczonego żądania. Przy nowym żądaniu usuwamy wpisy starsze niż okno i sprawdzamy, ile zostało.

```python
import time
from collections import deque


class SlidingWindowLog:
    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self.logs = {}                # key -> deque znaczników czasu

    def allow(self, key, now=None) -> bool:
        now = time.monotonic() if now is None else now
        log = self.logs.setdefault(key, deque())
        while log and log[0] <= now - self.window:
            log.popleft()             # wpis wypadł z okna
        if len(log) >= self.limit:
            return False
        log.append(now)
        return True
```

**Zalety:** wynik jest dokładny, bez żadnego przybliżenia. W każdym przedziale o długości okna przejdzie najwyżej `limit` żądań.

**Wady:** pamięć rośnie z limitem. Przy limicie 10 000 żądań na godzinę każdy aktywny klient to do 10 000 znaczników czasu. W Redisie realizuje się to posortowanym zbiorem (`ZADD`, `ZREMRANGEBYSCORE`, `ZCARD`) i przy milionach kluczy robi się drogo.

> [!note] Czy liczyć odrzucone żądania?
> W wersji powyżej odrzucone żądania nie trafiają do dziennika. Niektóre implementacje zapisują *wszystkie* próby. Wtedy klient, który nie przestaje wysyłać żądań, sam przedłuża sobie blokadę. Bywa to celowe (np. przy logowaniu), ale łatwo tym zaskoczyć uczciwych klientów.

### Sliding window counter (licznik przesuwnego okna)

Kompromis między dwoma poprzednimi algorytmami. Trzymamy tylko dwa liczniki stałych okien, bieżącego i poprzedniego, a liczbę żądań w przesuwnym oknie **szacujemy**. Zakładamy przy tym, że żądania z poprzedniego okna były rozłożone równomiernie.

```text
              poprzednie okno         bieżące okno
          ├────────────────────────┼────────────────────────┤
                    │◄──────── przesuwne okno (60 s) ───────►│
                    └ 70% poprzedniego ┘└ 30% bieżącego ┘
                                                    teraz ▲

szacunek = poprzedni × 0,70 + bieżący
```

Przykład: limit 100/min, w poprzedniej minucie było 80 żądań, w bieżącej 30. Minęło 18 s bieżącej minuty, więc przesuwne okno obejmuje jeszcze 42 s (70%) poprzedniej. Szacunek: `80 × 0,7 + 30 = 86`, czyli mieścimy się w limicie.

```python
import time


class SlidingWindowCounter:
    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self.state = {}               # key -> [numer_okna, bieżący, poprzedni]

    def allow(self, key, now=None) -> bool:
        now = time.monotonic() if now is None else now
        window_id = int(now // self.window)
        wid, current, previous = self.state.get(key, (window_id, 0, 0))
        if window_id == wid + 1:      # weszliśmy w następne okno
            previous, current = current, 0
        elif window_id > wid + 1:     # była dłuższa przerwa
            previous, current = 0, 0
        elapsed = (now % self.window) / self.window
        estimate = previous * (1 - elapsed) + current
        if estimate >= self.limit:
            self.state[key] = [window_id, current, previous]
            return False
        self.state[key] = [window_id, current + 1, previous]
        return True
```

**Zalety:** dwie liczby na klucz, a efekt granicy okien prawie znika. Cloudflare opisywał, że na ich ruchu to przybliżenie myliło się w znikomym ułamku przypadków.

**Wady:** to szacunek. Jeśli cały ruch poprzedniego okna przyszedł w jego ostatniej sekundzie, licznik zaniży wynik. W praktyce zwykle nie ma to znaczenia.

## 3. Token bucket (wiadro z żetonami)

Każdy klucz ma wiadro o pojemności `capacity` żetonów. Żetony dosypują się w stałym tempie, np. 10 na sekundę, ale wiadro nie może się przepełnić. Każde żądanie zabiera żeton. Gdy wiadro jest puste, żądanie zostaje odrzucone.

Dwa parametry mają tu osobne znaczenie:

| Parametr | Co określa | Przykład |
|---|---|---|
| `rate` (tempo uzupełniania) | średnią przepustowość w długim okresie | 10 żądań/s |
| `capacity` (pojemność) | największy dopuszczalny skok ruchu (*burst*) | 50 żądań naraz |

To główna zaleta token bucket: **pozwala na krótkie skoki**, a mimo to pilnuje średniej. Pasuje to do prawdziwych klientów. Aplikacja mobilna po otwarciu wysyła 15 żądań naraz, a potem przez minutę milczy. Przy fixed window lub sliding window z limitem 10/s część tych żądań zostałaby odrzucona.

### Implementacja bez timera

Naiwna implementacja uruchamia timer, który co sekundę dosypuje żetony do każdego wiadra. Przy milionie kluczy to milion zbędnych operacji na sekundę, w większości dla klientów, którzy już nic nie wysyłają.

Lepiej liczyć leniwie. Zapamiętujemy liczbę żetonów i czas ostatniej aktualizacji. Przy każdym żądaniu dosypujemy żetony za czas, który upłynął od tamtej chwili:

```python
import time


class TokenBucket:
    def __init__(self, capacity: float, rate: float):
        self.capacity = capacity      # maksymalna liczba żetonów
        self.rate = rate              # żetony na sekundę
        self.buckets = {}             # key -> (żetony, czas_aktualizacji)

    def allow(self, key, now=None, cost: float = 1) -> bool:
        now = time.monotonic() if now is None else now
        tokens, updated = self.buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - updated) * self.rate)
        if tokens < cost:
            self.buckets[key] = (tokens, now)
            return False
        self.buckets[key] = (tokens - cost, now)
        return True

    def retry_after(self, key, now=None, cost: float = 1) -> float:
        """Ile sekund trzeba poczekać, aż będzie `cost` żetonów."""
        now = time.monotonic() if now is None else now
        tokens, updated = self.buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - updated) * self.rate)
        return max(0.0, (cost - tokens) / self.rate)
```

Nowy klient zaczyna z pełnym wiadrem. Stan to dwie liczby, a obliczenia to kilka działań arytmetycznych, niezależnie od limitu.

### Warianty

- **Koszt żądania (`cost`).** Nie każde żądanie jest równie drogie. Wyszukiwanie pełnotekstowe może kosztować 5 żetonów, odczyt jednego rekordu 1. Tak liczą np. limity GraphQL, gdzie koszt zależy od złożoności zapytania.
- **Wyliczanie `Retry-After`.** Z liczby brakujących żetonów i tempa uzupełniania wiadomo dokładnie, kiedy klient może spróbować ponownie (metoda `retry_after` powyżej).
- **Pusty start.** Dla nowych kluczy wiadro może zaczynać puste lub częściowo napełnione, jeśli nie chcesz, by ktoś tworzący konta masowo dostawał pełny burst na każde z nich.
- **Dwa wiadra naraz.** Np. 10/s *oraz* 1000/h. Żądanie przechodzi tylko wtedy, gdy oba wiadra mają żeton. Uwaga: przy dwóch wiadrach nie zabieraj żetonu z pierwszego, jeśli drugie odmówi.

Token bucket stosują AWS API Gateway, Stripe i wiele innych dużych API. Ten sam mechanizm kształtuje ruch w routerach i w `tc` w Linuksie.

## 4. Leaky bucket (cieknące wiadro)

Obraz jest odwrotny niż w token bucket. Żądania wlewają się do wiadra, a wiadro **cieknie w stałym tempie** przez otwór w dnie. Jeśli żądania napływają szybciej, niż wiadro cieknie, poziom rośnie. Gdy wiadro się przepełni, kolejne żądania są odrzucane.

Leaky bucket wygładza ruch: na wyjściu tempo jest równe niezależnie od tego, jak nierówno żądania przychodzą. Ten algorytm stosuje się na dwa sposoby i łatwo je pomylić.

### Dwa zastosowania leaky bucket

#### 1. Jako kolejka

Wiadro to prawdziwa kolejka o ograniczonej długości. Żądania czekają w niej, a osobny proces wyjmuje je w stałym tempie, np. jedno co 100 ms. Gdy kolejka jest pełna, nowe żądania są odrzucane.

```python
import asyncio


class LeakyBucketQueue:
    def __init__(self, capacity: int, rate: float, handler):
        self.queue = asyncio.Queue(maxsize=capacity)
        self.interval = 1 / rate      # odstęp między wyjściami
        self.handler = handler        # coroutine obsługująca żądanie

    def submit(self, request) -> bool:
        try:
            self.queue.put_nowait(request)
            return True
        except asyncio.QueueFull:
            return False              # wiadro przepełnione

    async def run(self):
        while True:
            request = await self.queue.get()
            asyncio.create_task(self.handler(request))
            await asyncio.sleep(self.interval)
```

To dobry wybór, gdy **to ty jesteś klientem** cudzego API o sztywnym limicie, np. 10 wiadomości na sekundę w API komunikatora. Kolejka sama rozłoży wysyłkę w czasie. Ceną jest opóźnienie: żądanie na końcu pełnej kolejki czeka `capacity / rate` sekund.

#### 2. Jako miernik

Bez kolejki. Śledzimy tylko „poziom wody” w wiadrze, który z czasem spada. Żądanie podnosi poziom o 1. Jeśli wiadro by się przelało, żądanie jest odrzucane od razu, bez czekania.

```python
import time


class LeakyBucketMeter:
    def __init__(self, capacity: float, rate: float):
        self.capacity = capacity      # ile „wody” mieści wiadro
        self.rate = rate              # ile wycieka na sekundę
        self.levels = {}              # key -> (poziom, czas_aktualizacji)

    def allow(self, key, now=None) -> bool:
        now = time.monotonic() if now is None else now
        level, updated = self.levels.get(key, (0.0, now))
        level = max(0.0, level - (now - updated) * self.rate)
        if level + 1 > self.capacity:
            self.levels[key] = (level, now)
            return False
        self.levels[key] = (level + 1, now)
        return True
```

Porównaj ten kod z `TokenBucket`: to ten sam algorytm w lustrzanym odbiciu. Wolne miejsce w wiadrze to dokładnie liczba żetonów w token bucket. Leaky bucket jako miernik i token bucket z tymi samymi parametrami podejmują identyczne decyzje. Wariant tego pomysłu z jednym znacznikiem czasu zamiast poziomu to **GCRA** (Generic Cell Rate Algorithm), którego używa np. biblioteka `redis-cell`.

> [!tip] Jak to zapamiętać
> Kolejka *opóźnia* nadmiar, miernik i token bucket go *odrzucają*. Przy publicznym API zwykle lepiej szybko odrzucić z `429`, niż trzymać otwarte połączenie w kolejce.

## Który algorytm wybrać

| Algorytm | Pamięć na klucz | Dokładność | Bursty | Typowe zastosowanie |
|---|---|---|---|---|
| Fixed window | 1 licznik | słaba na granicach okien | do 2× limitu na styku okien | proste limity, kwoty dzienne/miesięczne |
| Sliding window log | do `limit` znaczników | dokładna | brak | niskie limity, gdzie liczy się precyzja (logowanie, SMS) |
| Sliding window counter | 2 liczniki | bardzo dobra (szacunek) | ograniczone | ogólne limity API |
| Token bucket | 2 liczby | dokładna | tak, kontrolowane przez `capacity` | publiczne API, klienci z naturalnymi skokami ruchu |
| Leaky bucket (kolejka) | kolejka | dokładna | wygładzane, nie odrzucane | wysyłka do zewnętrznego API o sztywnym limicie |
| Leaky bucket (miernik) | 2 liczby | dokładna | jak token bucket | to samo co token bucket |

Praktyczne wskazówki:

- **Nie wiesz, co wybrać?** Token bucket. Jest tani, dokładny i przyjazny dla prawdziwych klientów.
- **Kwoty w długich okresach** (np. 10 000 żądań miesięcznie w planie) rozlicza się zwykle stałym oknem kalendarzowym, bo tak rozumie to klient i tak wygląda faktura.
- **Niskie limity bezpieczeństwa** (5 prób logowania na 15 minut) liczy się dziennikiem. Wpisów jest mało, a dokładność ma znaczenie.
- **Wychodzące żądania do cudzego API** najlepiej przepuszczać przez kolejkę (leaky bucket jako kolejka).
- Algorytmy można łączyć, np. token bucket 20/s z burstem 100 *oraz* stałe okno 50 000 dziennie.

## Rate limiting na produkcji

Klasy powyżej trzymają stan w pamięci jednego procesu. Wystarczy to dla skryptu albo pojedynczej instancji, ale nie dla typowego wdrożenia.

### Wiele serwerów potrzebuje wspólnego stanu

Za load balancerem działają np. cztery instancje aplikacji, a każda ma własny słownik `buckets`. Klient z limitem 100/min może wtedy dostać do 400/min, bo każda instancja liczy osobno. Do tego stan znika przy każdym restarcie.

Typowe rozwiązanie to **Redis** jako wspólny magazyn liczników. Trzeba przy tym uważać na **wyścigi**. Sekwencja „odczytaj stan → policz → zapisz” wykonana z dwóch serwerów jednocześnie przepuści oba żądania, choć został jeden żeton. Operacja musi być atomowa.

**Fixed window w Redisie.** `INCR` jest atomowy. Czas wygaśnięcia ustawia się przy pierwszym żądaniu w oknie:

```text
INCR   rl:user42:29384750        → 1
EXPIRE rl:user42:29384750 60     (tylko gdy INCR zwrócił 1)
```

Jeśli proces padnie między `INCR` a `EXPIRE`, klucz zostanie bez wygaśnięcia na zawsze. Dlatego obie komendy łączy się w transakcję `MULTI`/`EXEC`, `SET ... NX EX` przed `INCR` albo skrypt Lua.

**Token bucket w Redisie.** Redis wykonuje skrypt Lua atomowo, więc cała logika „dosyp, sprawdź, zabierz” dzieje się w jednym kroku:

```lua
-- KEYS[1] = klucz wiadra, ARGV = pojemność, tempo (żetony/s), koszt
local capacity = tonumber(ARGV[1])
local rate     = tonumber(ARGV[2])
local cost     = tonumber(ARGV[3])

local t   = redis.call('TIME')                -- zegar Redisa, wspólny dla wszystkich
local now = tonumber(t[1]) + tonumber(t[2]) / 1e6

local state  = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts     = tonumber(state[2]) or now

tokens = math.min(capacity, tokens + (now - ts) * rate)
local allowed = 0
if tokens >= cost then
  tokens  = tokens - cost
  allowed = 1
end

redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate) + 1)
return {allowed, tostring(tokens)}            -- tostring, bo Redis obcina liczby do int
```

Wywołanie z Pythona (`pip install redis`):

```python
import redis

r = redis.Redis()
token_bucket = r.register_script(open("token_bucket.lua").read())

allowed, tokens = token_bucket(keys=["rl:user42"], args=[50, 10, 1])
if not allowed:
    ...  # odpowiedz 429
```

Dwie rzeczy w tym skrypcie są celowe:

- **Czas pochodzi z Redisa (`TIME`), a nie z serwerów aplikacji.** Zegary na różnych maszynach zawsze trochę się rozjeżdżają. Gdyby każdy serwer podawał swój czas, wiadro mogłoby „cofać się w czasie” i dostawać ujemne przyrosty.
- **`EXPIRE` sprząta po nieaktywnych klientach.** Po `capacity / rate` sekundach wiadro i tak byłoby pełne, więc klucz można usunąć. Brak klucza oznacza pełne wiadro.

> [!warning] Redis jako pojedynczy punkt awarii
> Rate limiter sprawdzany przy każdym żądaniu dokłada opóźnienie (zwykle poniżej milisekundy w tej samej sieci) i nową zależność. Z góry zdecyduj, co robi aplikacja, gdy Redis nie odpowiada:
> - **fail open:** przepuszczaj wszystko. Usługa działa, ale chwilowo bez limitów. Typowe dla limitów „dla wygody”.
> - **fail closed:** odrzucaj wszystko. Bezpieczniej dla logowania czy drogich operacji, ale awaria Redisa staje się awarią całego API.
>
> Częsty kompromis: przy braku Redisa przełącz się na lokalny limiter w pamięci z limitem podzielonym przez liczbę instancji.

### Powiedz klientom, gdzie stoją

Dobrze zaprojektowany limit jest przewidywalny dla klienta. Odpowiedź po przekroczeniu limitu:

```http
HTTP/1.1 429 Too Many Requests
Content-Type: application/json
Retry-After: 12
RateLimit-Limit: 100
RateLimit-Remaining: 0
RateLimit-Reset: 12

{"error": "rate_limited", "message": "Limit 100 żądań na minutę. Spróbuj ponownie za 12 s."}
```

| Nagłówek | Znaczenie |
|---|---|
| `Retry-After` | Standard HTTP (RFC 9110): ile sekund odczekać, ewentualnie data. Najważniejszy, rozumieją go biblioteki klienckie. |
| `RateLimit-Limit` | Limit w bieżącym oknie. |
| `RateLimit-Remaining` | Ile żądań jeszcze zostało. |
| `RateLimit-Reset` | Za ile sekund limit się odnowi. |

Nagłówki `RateLimit-*` warto wysyłać przy **każdej** odpowiedzi, nie tylko przy `429`. Dobrze napisany klient zwolni wtedy, zanim w ogóle trafi na limit. Wiele API (GitHub, Twitter/X) używa starszej wersji z prefiksem `X-RateLimit-*`. W IETF trwają prace nad standardem tych nagłówków, a ich format zmieniał się między wersjami szkicu. Najnowsze wersje mają pola `RateLimit` i `RateLimit-Policy`.

> [!note] Drugą stroną jest klient
> Gdy piszesz klienta cudzego API, respektuj `Retry-After`. Gdy go brak, ponawiaj z wykładniczym odstępem i losowym rozrzutem (*exponential backoff with jitter*). Bez rozrzutu wszyscy odrzuceni klienci wrócą w tej samej chwili.

### Inne decyzje do podjęcia

- **Klucz limitu.** Sam adres IP zawodzi przy NAT-cie (cała firma lub sieć komórkowa za jednym adresem) i za proxy, gdzie prawdziwy adres siedzi w `X-Forwarded-For`. Ufaj temu nagłówkowi tylko wtedy, gdy ustawia go Twój własny load balancer. Dla zalogowanych użytkowników lepsze jest ID konta lub klucz API.
- **Limity per endpoint.** `GET /products` i `POST /login` nie powinny mieć tego samego limitu. Logowanie i reset hasła wymagają ostrych limitów, także per konto, a nie tylko per IP.
- **Poziomy klientów.** Plan darmowy, płatny i partnerski mają różne limity. Trzymaj je w konfiguracji, nie w kodzie.
- **Warstwa.** Limit na brzegu (CDN, API gateway, reverse proxy) chroni przed zalewem ruchu, zanim dotrze do aplikacji. Limit w aplikacji zna użytkownika, plan i koszt operacji. Często stosuje się oba.
- **Gotowe narzędzia zamiast własnego kodu.** nginx ma wbudowany leaky bucket:

  ```nginx
  limit_req_zone $binary_remote_addr zone=api:10m rate=10r/s;

  server {
      location /api/ {
          limit_req zone=api burst=20 nodelay;
          limit_req_status 429;
      }
  }
  ```

  Podobne mechanizmy mają Envoy, Traefik, Kong i Cloudflare. W Pythonie popularne są `limits` i `slowapi` (FastAPI), w Node.js `express-rate-limit`.
- **Monitoring.** Loguj odrzucenia z kluczem i endpointem. Nagły wzrost liczby `429` może oznaczać atak, ale też błąd we własnej aplikacji mobilnej albo za niski limit po udanym starcie produktu.
- **Testy.** Wstrzykiwany czas (parametr `now` w przykładach) pozwala testować limity bez `sleep`. Test „201. żądanie w oknie zostaje odrzucone” trwa wtedy milisekundy.

## Podsumowanie

- **Fixed window** jest najprostszy, ale na styku okien przepuszcza do dwóch razy więcej ruchu.
- **Sliding window log** jest dokładny, ale zużywa pamięć proporcjonalnie do limitu.
- **Sliding window counter** to tani i w praktyce wystarczająco dokładny kompromis.
- **Token bucket** pilnuje średniej i jednocześnie pozwala na kontrolowane skoki ruchu. To najlepszy wybór domyślny.
- **Leaky bucket** jako kolejka wygładza ruch kosztem opóźnienia. Jako miernik jest lustrzanym odbiciem token bucket.
- Na produkcji: wspólny stan (Redis), atomowe operacje (Lua), czas z jednego źródła, decyzja *fail open* albo *fail closed*, `429` z `Retry-After` i nagłówkami `RateLimit-*`.
