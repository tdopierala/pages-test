---
title: Jak działa rate limiting: token bucket, leaky bucket i sliding window
description: Fixed window, sliding window, token bucket i leaky bucket: jak działają, czym się różnią, który wybrać i jak przenieść limity na wiele serwerów z Redisem.
date: 2026-12-17
tags: api, algorytmy, backend, redis
kind: Własny artykuł
---

# Jak działa rate limiting: token bucket, leaky bucket i sliding window

---

Załóżmy, że właśnie udostępniłeś publiczne API. Ruch jest stabilny i wszystko działa tak, jak się spodziewasz.

Nagle jeden z konsumentów API zaczyna wywoływać je w pętli. W ciągu kilku minut wysyła 5000 żądań na sekundę. Baza danych i serwer zwalniają, a wszyscy pozostali użytkownicy zaczynają dostawać timeouty.

**Rate limiting** (ograniczanie liczby żądań) może temu zapobiec. Wyznacza górny limit żądań, jakie klient może wysłać w danym okresie, dzięki czemu jeden wadliwy klient nie położy usługi wszystkim pozostałym.

Sama idea jest prosta, ale można ją zaimplementować na kilka sposobów, a każdy z nich inaczej zachowuje się przy ruchu przychodzącym seriami. W tym artykule poznasz cztery najpopularniejsze algorytmy:

1. Fixed window counter (licznik stałego okna)
2. Sliding window (okno przesuwne) — w wariancie z logiem i z licznikiem
3. Token bucket (wiadro z żetonami)
4. Leaky bucket (dziurawe wiadro)

Dla każdego zobaczysz, jak działa, krótką implementację w JavaScripcie oraz w jakich sytuacjach przestaje się sprawdzać. Na końcu znajdziesz tabelę porównawczą, która pomoże wybrać podejście najlepsze dla Twojego projektu.

### Co omówimy

- [Czym jest rate limiting?](#czym-jest-rate-limiting)
- [1. Fixed window counter](#1-fixed-window-counter)
- [2. Sliding window](#2-sliding-window)
- [3. Token bucket](#3-token-bucket)
- [4. Leaky bucket](#4-leaky-bucket)
- [Który algorytm wybrać?](#który-algorytm-wybrać)
- [Wdrożenie produkcyjne](#wdrożenie-produkcyjne)
- [Podsumowanie](#podsumowanie)

### Wymagania wstępne

Powinieneś swobodnie czytać podstawowy JavaScript (klasy, `Map`, `Date.now()`) i mieć ogólne pojęcie o tym, czym jest HTTP API. Nie potrzebujesz żadnej wcześniejszej wiedzy o rate limitingu.

## Czym jest rate limiting?

Rate limiter stoi przed Twoją usługą i dla każdego przychodzącego żądania odpowiada na jedno pytanie: czy to żądanie należy teraz przepuścić, czy odrzucić?

Żeby na nie odpowiedzieć, potrzebuje kilku informacji:

- **Klucza**, który identyfikuje, kto wysyła żądanie. Zwykle jest to klucz API, identyfikator użytkownika lub adres IP.
- **Limitu**, np. „100 żądań na minutę”.
- **Stanu**, który śledzi, jaką część limitu dany klucz już wykorzystał.

Gdy klient przekroczy limit, w HTTP API przyjęło się odrzucać żądanie z kodem statusu `429 Too Many Requests`. Wiele API wysyła też nagłówek `Retry-After`, który informuje klienta, ile powinien odczekać przed ponowną próbą.

Jeszcze jedno pojęcie, które będzie się przewijać przez cały artykuł, to **burst** (seria). Burst to krótki skok liczby żądań, które przychodzą tuż po sobie — np. strona, która w chwili załadowania wysyła 20 wywołań API.

Wybór algorytmu w dużej mierze sprowadza się do jednego pytania: **jak traktować serie?** Niektóre algorytmy na nie pozwalają, inne je wygładzają, a jeszcze inne przypadkiem przepuszczają znacznie więcej, niż zamierzałeś. Od tego ostatniego przypadku zaczniemy.

## 1. Fixed window counter

Licznik stałego okna to najprostszy rate limiter, jaki można zbudować. Dzielisz czas na stałe bloki (np. po jednej minucie) i dla każdego klucza trzymasz licznik dla bieżącego bloku. Każde żądanie zwiększa licznik o jeden. Jeśli licznik przekroczy limit, żądanie zostaje odrzucone. Gdy zaczyna się kolejna minuta, licznik wraca do zera.

```javascript
class FixedWindowLimiter {
  constructor(limit, windowMs) {
    this.limit = limit;
    this.windowMs = windowMs;
    this.counters = new Map(); // klucz -> { window, count }
  }

  allow(key) {
    const window = Math.floor(Date.now() / this.windowMs);
    const entry = this.counters.get(key);

    if (!entry || entry.window !== window) {
      // Pierwsze żądanie w nowym oknie: zerujemy licznik
      this.counters.set(key, { window, count: 1 });
      return true;
    }

    if (entry.count < this.limit) {
      entry.count++;
      return true;
    }

    return false;
  }
}

const limiter = new FixedWindowLimiter(100, 60_000); // 100 żądań na minutę
```

`Math.floor(Date.now() / this.windowMs)` zamienia bieżący znacznik czasu na numer okna. Każdy znacznik czasu z tej samej minuty daje ten sam numer, więc wszystkie dzielą jeden licznik.

To rozwiązanie jest tanie: jedna liczba na klucz i stały czas obsługi każdego żądania. Łatwo też przewidzieć jego zachowanie, dlatego spotkasz je w wielu prawdziwych systemach.

### Problem granicy okna

Stałe okna mają jedną dobrze znaną wadę. Załóżmy, że limit wynosi 100 żądań na minutę, a klient wysyła:

- 100 żądań o 12:00:59
- 100 żądań o 12:01:00

Pierwsza paczka trafia na koniec okna 12:00, a druga na początek okna 12:01. Każde okno widzi dokładnie 100 żądań, więc wszystkie zostają przepuszczone.

![e8069ee7-e61a-40d9-9147-3045cac08c71](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/e8069ee7-e61a-40d9-9147-3045cac08c71.png)

Jednak z punktu widzenia serwera właśnie przyszło 200 żądań w ciągu mniej więcej sekundy. To źle, bo limit jest w gruncie rzeczy obietnicą dotyczącą obciążenia. Wybrałeś 100 na minutę, bo tyle Twoje serwery i baza danych bez trudu obsłużą od jednego klienta, gdy żądania rozkładają się na całą minutę.

200 żądań w jednej sekundzie to zupełnie inne obciążenie. Przez tę jedną sekundę klient uderza w Ciebie z prędkością około 200 żądań na sekundę, podczas gdy 100 na minutę daje średnio mniej niż 2 na sekundę. Taki skok może wyczerpać pulę połączeń z bazą danych, zapełnić pulę workerów i spowolnić odpowiedzi dla wszystkich pozostałych użytkowników.

To dokładnie ta sytuacja, której rate limiter miał zapobiec — i właśnie po to istnieje kolejna rodzina algorytmów.

## 2. Sliding window

Okno przesuwne eliminuje moment resetu. Zamiast pytać „ile żądań przyszło w tej kalendarzowej minucie?”, pyta „ile żądań przyszło w ciągu ostatnich 60 sekund, licząc wstecz od teraz?”. Okno przesuwa się z każdym żądaniem, więc nie ma krawędzi, którą dałoby się wykorzystać.

Są dwa popularne sposoby, by to zbudować.

### Sliding window log

Pierwszy sposób to tzw. **sliding window log** (log okna przesuwnego). To podejście dokładne, w przeciwieństwie do szacunku, który zobaczysz w następnym podrozdziale. Przechowuje zapis („log”) czasu każdego przepuszczonego żądania, dzięki czemu może precyzyjnie policzyć, ile z nich mieści się w ostatnich 60 sekundach.

```javascript
class SlidingWindowLog {
  constructor(limit, windowMs) {
    this.limit = limit;
    this.windowMs = windowMs;
    this.logs = new Map(); // klucz -> tablica znaczników czasu
  }

  allow(key) {
    const now = Date.now();
    const log = this.logs.get(key) ?? [];

    // Usuwamy znaczniki czasu, które wysunęły się poza okno
    while (log.length > 0 && log[0] <= now - this.windowMs) {
      log.shift();
    }

    if (log.length < this.limit) {
      log.push(now);
      this.logs.set(key, log);
      return true;
    }

    this.logs.set(key, log);
    return false;
  }
}
```

Oto krok po kroku, jak ten kod wyznacza okno przesuwne:

1. Każdy klucz ma własną tablicę znaczników czasu. Nowe znaczniki zawsze trafiają na koniec, więc tablica pozostaje posortowana od najstarszego do najnowszego.
2. Gdy przychodzi żądanie, `now - this.windowMs` wyznacza początek okna przesuwnego: moment dokładnie 60 sekund temu. Każdy znacznik czasu z tej chwili lub wcześniejszy wysunął się już poza okno.
3. Pętla `while` usuwa znaczniki z początku tablicy, dopóki są za stare. Ponieważ tablica jest posortowana, pierwszy znacznik mieszczący się w oknie oznacza, że wszystkie kolejne też się w nim mieszczą — pętla może się więc w tym miejscu zatrzymać.
4. To, co zostaje w tablicy, to dokładnie żądania przepuszczone w ciągu ostatnich 60 sekund. Jeśli jest ich mniej niż `limit`, nowe żądanie zostaje przepuszczone, a jego znacznik czasu dopisany. W przeciwnym razie żądanie jest odrzucane i nic nie zostaje zapisane, więc odrzucone żądania nie obciążają limitu klienta.

Przykład z limitem 5 na minutę. Przepuszczono żądania o 12:00:10, 12:00:20, 12:00:30, 12:00:40 i 12:00:50.

- Nowe żądanie przychodzi o 12:01:05. Okno zaczyna się o 12:00:05, więc wszystkie pięć znaczników wciąż się w nim mieści. Log jest pełny, więc żądanie zostaje odrzucone.
- Kolejne żądanie przychodzi o 12:01:15. Teraz okno zaczyna się o 12:00:15, więc pętla usuwa 12:00:10. Zostają cztery znaczniki, więc żądanie zostaje przepuszczone, a 12:01:15 trafia do logu.

Zauważ, że okno w ogóle nie jest powiązane z minutami na zegarze. Zawsze obejmuje 60 sekund tuż przed bieżącym żądaniem, dlatego nie ma granicy, którą klient mógłby wykorzystać.

To rozwiązanie jest idealnie dokładne. W przykładzie 12:00:59 / 12:01:00 druga paczka 100 żądań zostałaby odrzucona, bo pierwsze 100 wciąż mieści się w ostatnich 60 sekundach.

![7bef10bf-c85b-4db3-8848-410d26c7d0be](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/7bef10bf-c85b-4db3-8848-410d26c7d0be.png)

Ceną jest pamięć. Limit 1000 żądań na godzinę oznacza przechowywanie do 1000 znaczników czasu na klucz. Pomnóż to przez milion kluczy API, a robi się drogo.

### Sliding window counter

Licznik okna przesuwnego to sprytny kompromis. Podobnie jak stałe okno trzyma tylko dwie liczby na klucz, ale wykorzystuje je do oszacowania, co zobaczyłoby prawdziwe okno przesuwne.

![cfcd5010-45ca-40d2-872c-24992fef7ff2](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/cfcd5010-45ca-40d2-872c-24992fef7ff2.png)

Przechowuje liczbę żądań dla bieżącego stałego okna i dla poprzedniego. Następnie zakłada, że żądania z poprzedniego okna rozkładały się w nim równomiernie, i liczy tylko tę część, która wciąż nakłada się na ostatnie 60 sekund:

![Wzór: szacowana liczba = liczba z poprzedniego okna × (długość okna − czas, który upłynął w bieżącym oknie) / długość okna + liczba z bieżącego okna.](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/54fb6f8a-9cbc-4dda-8de5-4a6c6b146973.png)

Słownie: szacowana liczba żądań to liczba z poprzedniego okna pomnożona przez tę część poprzedniego okna, która wciąż nakłada się na ostatnie 60 sekund, plus liczba z bieżącego okna. Ta część to długość okna minus czas, który już upłynął w bieżącym oknie, podzielona przez długość okna. W postaci kodu:

```javascript
estimated = previous * ((windowMs - elapsed) / windowMs) + current;
```

Przykład. Limit wynosi 100 na minutę. W poprzedniej minucie przyszło 80 żądań. Jesteś 15 sekund w bieżącą minutę, a do tej pory przyszło w niej 30 żądań.

Okno przesuwne obejmuje ostatnie 45 sekund poprzedniej minuty, czyli 75% z niej. Szacunek wynosi więc 80 × 0,75 + 30 = 90. To mniej niż 100, więc żądanie zostaje przepuszczone.

```javascript
class SlidingWindowCounter {
  constructor(limit, windowMs) {
    this.limit = limit;
    this.windowMs = windowMs;
    this.state = new Map(); // klucz -> { window, current, previous }
  }

  allow(key) {
    const now = Date.now();
    const window = Math.floor(now / this.windowMs);
    let s = this.state.get(key);

    if (!s) {
      s = { window, current: 0, previous: 0 };
      this.state.set(key, s);
    }

    if (s.window !== window) {
      // Przejście do nowego okna. Jeśli minęło więcej niż jedno okno, stara liczba jest nieaktualna.
      s.previous = window === s.window + 1 ? s.current : 0;
      s.current = 0;
      s.window = window;
    }

    const elapsed = now - window * this.windowMs;
    const weight = (this.windowMs - elapsed) / this.windowMs;
    const estimated = s.previous * weight + s.current;

    if (estimated < this.limit) {
      s.current++;
      return true;
    }

    return false;
  }
}
```

To przybliżenie, bo prawdziwy ruch nie rozkłada się równomiernie. Mimo to niemal całkowicie zamyka lukę na granicy okien, zużywając równie mało pamięci co stałe okno. Właśnie ten kompromis sprawia, że jest to popularny wybór przy rate limitingu API na dużą skalę.

## 3. Token bucket

Wszystkie algorytmy oparte na oknach liczą żądania. Token bucket podchodzi do problemu inaczej: przydziela każdemu klientowi budżet, który z czasem się odnawia.

![2f2ebd1f-40b5-427f-a62c-8c8fefe5d6ac](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/2f2ebd1f-40b5-427f-a62c-8c8fefe5d6ac.png)

Wyobraź sobie wiadro, w którym znajdują się żetony (tokeny):

- Wiadro ma maksymalną **pojemność**, np. 10 żetonów.
- Żetony skapują do niego w stałym **tempie uzupełniania**, np. 1 żeton na sekundę.
- Każde żądanie, żeby zostać obsłużone, musi wyjąć z wiadra jeden żeton.
- Jeśli wiadro jest puste, żądanie zostaje odrzucone.
- Jeśli wiadro jest już pełne, nowe żetony się przelewają i przepadają.

Te dwie liczby sterują dwiema różnymi rzeczami i to właśnie czyni ten algorytm użytecznym:

- Tempo uzupełniania wyznacza długoterminową średnią. Przy 1 żetonie na sekundę klient nie utrzyma więcej niż 60 żądań na minutę, cokolwiek by robił.
- Pojemność wyznacza maksymalną serię. Klient, który przez jakiś czas był bezczynny, ma pełne wiadro 10 żetonów, więc może natychmiast wysłać 10 żądań. Potem jest już ograniczony tempem uzupełniania.

Odpowiada to temu, jak zachowują się prawdziwi klienci. Użytkownik otwiera aplikację, ta wysyła serię wywołań, żeby załadować stronę, po czym się wycisza. Token bucket przepuszcza taką serię, a jednocześnie ogranicza długotrwałe nadużycia.

Możesz zajrzeć do tego [interaktywnego wizualizatora token bucket](https://scaleengineer.com/algorithms/token-bucket), który pomoże dokładnie zrozumieć jego działanie.

### Implementacja bez timera

Mogłoby się wydawać, że potrzebny jest timer w tle, który co sekundę dodaje żeton. Wcale nie. Wystarczy przechowywać liczbę żetonów i czas ostatniej aktualizacji. Gdy przychodzi żądanie, obliczasz, ile żetonów *skapnęłoby* od tamtej chwili, dodajesz je (nie przekraczając pojemności) i dopiero wtedy sprawdzasz.

```javascript
class TokenBucket {
  constructor(capacity, refillPerSecond) {
    this.capacity = capacity;
    this.refillPerMs = refillPerSecond / 1000;
    this.buckets = new Map(); // klucz -> { tokens, lastRefill }
  }

  allow(key) {
    const now = Date.now();
    const bucket = this.buckets.get(key) ?? {
      tokens: this.capacity, // nowi klienci zaczynają z pełnym wiadrem
      lastRefill: now,
    };

    // Dodajemy żetony, które skapnęły od ostatniego żądania
    const elapsed = now - bucket.lastRefill;
    bucket.tokens = Math.min(
      this.capacity,
      bucket.tokens + elapsed * this.refillPerMs
    );
    bucket.lastRefill = now;
    this.buckets.set(key, bucket);

    if (bucket.tokens >= 1) {
      bucket.tokens -= 1;
      return true;
    }

    return false;
  }
}

const limiter = new TokenBucket(10, 1); // serie do 10, potem 1 żądanie/sekundę
```

Ta sztuczka z „leniwym uzupełnianiem” (lazy refill) sprawia, że token bucket jest praktyczny. Każdy klucz potrzebuje tylko dwóch liczb, a każde żądanie to odrobina arytmetyki. Nie ma timera ani przechowywania danych dla każdego żądania.

Żetony mogą być też ułamkowe. Jeśli przy tempie 1 żetonu na sekundę minęło 500 ms, wiadro zyskuje 0,5 żetonu. Dlatego warunek brzmi `tokens >= 1`, a nie `tokens > 0`.

### Warianty

Przyjemną cechą token bucket jest to, że żądanie nie musi kosztować dokładnie jednego żetonu. Kosztowny endpoint, np. wyszukiwanie czy eksport pliku, może kosztować 5 żetonów, a tani — 1. Pozwala to chronić system na podstawie rzeczywistego obciążenia, a nie samej liczby żądań.

Token bucket to jeden z najczęściej stosowanych algorytmów rate limitingu. Wiele chmurowych bramek API opisuje swoje ustawienia throttlingu jako tempo w stanie ustalonym plus limit serii — a to dokładnie tempo uzupełniania i pojemność.

## 4. Leaky bucket

Leaky bucket brzmi jak bliźniak token bucket i w jednej ze swoich postaci rzeczywiście prawie nim jest. Zwykle jednak służy innemu celowi: sprawia, że ruch wypływa w stałym tempie.

![4273a074-1b32-45d6-8c03-0952d24179b1](https://cdn.hashnode.com/uploads/covers/5e67b2064d4d590c43258f2f/4273a074-1b32-45d6-8c03-0952d24179b1.png)

Wyobraź sobie wiadro z małą dziurką w dnie:

- Każde przychodzące żądanie wlewa do wiadra trochę wody.
- Woda wycieka przez dziurkę w stałym tempie.
- Jeśli żądanie spowodowałoby przelanie się wiadra, zostaje odrzucone.

Bez względu na to, jak nierówno woda się wlewa, zawsze wycieka w tym samym, stałym tempie. To kluczowa idea: leaky bucket **wygładza** ruch, podczas gdy token bucket **dopuszcza** serie.

### Dwa sposoby użycia leaky bucket

Leaky bucket występuje w dwóch postaciach i warto nauczyć się je rozróżniać.

#### 1. Jako kolejka

Przychodzące żądania czekają w kolejce o stałym rozmiarze, a worker przetwarza je w stałym tempie, np. jedno co 100 ms. Jeśli kolejka jest pełna, nowe żądania są odrzucane.

Tutaj wiadro jest dosłownie kolejką, a ruch wyjściowy jest idealnie równy. Przydaje się to, gdy to, co stoi za limiterem, radzi sobie tylko ze stałym tempem — np. zewnętrzne API ze ścisłym limitem albo powolna usługa niżej w łańcuchu.

Przykład. Wywołujesz API płatności, które pozwala na najwyżej 10 żądań na sekundę, a Twoja aplikacja czasem generuje serie 80 wywołań naraz. Możesz postawić przed nim kolejkę leaky bucket, która wypuszcza jedno żądanie co 100 ms i mieści najwyżej 50 oczekujących żądań:

```javascript
class LeakyBucketQueue {
  constructor(capacity, leakIntervalMs, handler) {
    this.capacity = capacity;
    this.handler = handler;
    this.queue = [];

    // „Wyciek”: wypuszczamy jedno żądanie w stałym tempie
    this.timer = setInterval(() => this.leak(), leakIntervalMs);
  }

  submit(request) {
    if (this.queue.length >= this.capacity) {
      return false; // Wiadro jest pełne: odrzucamy
    }
    this.queue.push(request);
    return true;
  }

  leak() {
    const next = this.queue.shift();
    if (next) {
      this.handler(next);
    }
  }

  stop() {
    clearInterval(this.timer);
  }
}

const sendToPaymentsApi = (req) => console.log(`${Date.now()} sent request ${req.id}`);
const bucket = new LeakyBucketQueue(50, 100, sendToPaymentsApi);

// Seria 80 żądań przychodzi naraz
for (let id = 1; id <= 80; id++) {
  if (!bucket.submit({ id })) {
    console.log(`rejected request ${id}`);
  }
}
```

Po uruchomieniu żądania od 51 do 80 są od razu odrzucane, bo kolejka mieści tylko 50. Żądania od 1 do 50 są następnie wysyłane co 100 ms, więc API płatności widzi równe 10 na sekundę zamiast skoku 80.

Ceną jest czas oczekiwania. Żądanie nr 50 czeka w kolejce około 5 sekund (50 × 100 ms), zanim zostanie wysłane. Steruje tym pojemność: większa kolejka odrzuca mniej żądań, ale ostatnie z nich dłużej czekają.

#### 2. Jako miernik

Zamiast kolejkować, śledzisz „poziom wody” dla każdego klucza i odrzucasz żądania, które spowodowałyby przelanie. Żądanie jest obsługiwane natychmiast albo wcale.

```javascript
class LeakyBucket {
  constructor(capacity, leakPerSecond) {
    this.capacity = capacity;
    this.leakPerMs = leakPerSecond / 1000;
    this.buckets = new Map(); // klucz -> { level, lastLeak }
  }

  allow(key) {
    const now = Date.now();
    const bucket = this.buckets.get(key) ?? { level: 0, lastLeak: now };

    // Odejmujemy wodę, która wyciekła od ostatniego żądania
    const elapsed = now - bucket.lastLeak;
    bucket.level = Math.max(0, bucket.level - elapsed * this.leakPerMs);
    bucket.lastLeak = now;
    this.buckets.set(key, bucket);

    if (bucket.level + 1 <= this.capacity) {
      bucket.level += 1;
      return true;
    }

    return false;
  }
}
```

Jeśli porównasz ten kod z kodem token bucket, zauważysz, że to ta sama logika odwrócona do góry nogami.

Token bucket zaczyna pełny i opróżnia się w miarę napływu żądań. Leaky bucket w roli miernika zaczyna pusty i napełnia się w miarę napływu żądań. Miernik leaky bucket o pojemności 10 i tempie wycieku 1 na sekundę przepuszcza i odrzuca dokładnie te same żądania co token bucket o pojemności 10 i tempie uzupełniania 1 na sekundę.

Prawdziwa różnica między nimi polega więc na tym, *co robisz z żądaniami*. Jeśli je kolejkujesz i wypuszczasz w stałym tempie, kształtujesz ruch za pomocą leaky bucket. Jeśli przepuszczasz dozwolone żądania od razu, używasz token bucket.

## Który algorytm wybrać?

Porównanie algorytmów obok siebie:

| Algorytm | Pamięć na klucz | Dokładność | Jak traktuje serie | Do czego się nadaje |
|---|---|---|---|---|
| Fixed window | 2 liczby | Niska: na granicy okien do 2× limitu | Dopuszcza je, łącznie z luką na granicy | Narzędzia wewnętrzne, przybliżone limity, szybkie prototypy |
| Sliding window log | Jeden znacznik czasu na żądanie | Dokładna | Nigdy nie przekracza limitu w żadnym oknie | Niskie limity, gdzie liczy się precyzja, np. próby logowania |
| Sliding window counter | 3 liczby | Dobre przybliżenie | W większości blokuje lukę na granicy | Publiczne API na dużą skalę |
| Token bucket | 2 liczby | Dokładna w ramach swojego modelu | Dopuszcza serie do wysokości pojemności | API dla użytkowników z klientami wysyłającymi serie |
| Leaky bucket (kolejka) | Kolejka żądań | Dokładne tempo wyjściowe | Wygładza je w równy strumień | Ochrona usługi niżej w łańcuchu, która wymaga stałego tempa |

Jeśli potrzebujesz po prostu domyślnego wyboru, oto rozsądna reguła kciuka:

- Budujesz typowe API? Zacznij od token bucket. Jest tani, łagodnie radzi sobie z rzeczywistym ruchem przychodzącym seriami, a jego dwa parametry łatwo wytłumaczyć użytkownikom.
- Potrzebujesz twardej gwarancji „nie więcej niż N w dowolnym kroczącym oknie”? Użyj sliding window counter albo wersji z logiem, jeśli limit jest niewielki.
- Wywołujesz coś, co przyjmuje tylko stałe tempo? Postaw przed tym kolejkę leaky bucket.
- Potrzebujesz czegoś działającego w dziesięć minut? Stałe okno wystarczy, o ile akceptujesz przypadek brzegowy.

## Wdrożenie produkcyjne

Kod w tym artykule przechowuje stan w javascriptowej `Map`, co świetnie sprawdza się do nauki. W prawdziwym wdrożeniu pojawia się kilka dodatkowych kwestii.

### Wiele serwerów wymaga współdzielonego stanu

Jeśli Twoje API działa na czterech serwerach za load balancerem, każdy z nich ma własną `Map`. Klient z limitem 100 żądań na minutę mógłby dostać po 100 na każdym serwerze, czyli łącznie 400.

Typowym rozwiązaniem jest trzymanie liczników we współdzielonym, szybkim magazynie, takim jak Redis. Stałe okno to tylko kilka poleceń:

```javascript
async function allowFixedWindow(redis, key, limit, windowSeconds) {
  const window = Math.floor(Date.now() / 1000 / windowSeconds);
  const redisKey = `ratelimit:${key}:${window}`;

  const count = await redis.incr(redisKey);
  if (count === 1) {
    // Pierwsze żądanie w tym oknie: niech klucz sam się wyczyści
    await redis.expire(redisKey, windowSeconds);
  }

  return count <= limit;
}
```

`INCR` w Redisie jest atomowe, więc dwa serwery zwiększające licznik w tej samej chwili nie zgubią żadnego zliczenia.

Algorytmy, które odczytują wartość, wykonują obliczenia i zapisują ją z powrotem (jak token bucket), wymagają większej ostrożności. Jeśli dwa serwery odczytają tę samą liczbę żetonów w tym samym momencie, oba mogą przepuścić żądanie, choć został tylko jeden żeton. Częstym rozwiązaniem jest wykonanie kroku odczyt–obliczenie–zapis jako jednego skryptu Lua wewnątrz Redisa, który wykonuje się atomowo.

### Informuj klientów, na czym stoją

Dobry rate limiter nie tylko odrzuca żądania. Informuje też klientów, jak blisko są limitu, żeby dobrze zachowujący się klienci mogli sami zwolnić. Wiele API dołącza do każdej odpowiedzi nagłówki takie jak te:

```
X-RateLimit-Limit: 100
X-RateLimit-Remaining: 37
X-RateLimit-Reset: 1764331260
```

Istnieje też szkic IETF, który standaryzuje to w postaci nagłówków `RateLimit` i `RateLimit-Policy` — warto się z nim zapoznać, jeśli projektujesz nowe API. A gdy już odrzucasz żądanie, wyślij `429` z nagłówkiem `Retry-After`.

### Inne kwestie do rozstrzygnięcia

- **Co jest kluczem?** Limitowanie po adresie IP jest proste, ale niesprawiedliwe dla użytkowników za wspólną siecią biurową lub komórkową. Limitowanie po kluczu API lub identyfikatorze użytkownika jest sprawiedliwsze — o ile go masz.
- **Sprzątaj stary stan.** `Map` w pamięci rośnie w nieskończoność, jeśli nie usuwasz bezczynnych kluczy. Klucze Redisa z czasem wygaśnięcia załatwiają to za Ciebie.
- **Fail open czy fail closed?** Jeśli instancja Redisa padnie, przepuszczasz wszystkie żądania czy je blokujesz? Większość publicznych API wybiera fail open, bo krótki czas bez limitów jest lepszy niż całkowita awaria.
- **Być może nie musisz tego budować.** Reverse proxy i bramki API często mają wbudowany rate limiting. Na przykład moduł `limit_req` w nginx korzysta z metody leaky bucket. Sięgnij po takie rozwiązania, zanim napiszesz własne.

## Podsumowanie

Rate limiting sprowadza się do jednej decyzji podejmowanej tysiące razy na sekundę: przepuścić czy odrzucić. Wybrany algorytm decyduje o tym, jak tę decyzję odczuwają Twoi użytkownicy.

- **Fixed window** jest prosty, ale na granicy okien przepuszcza dwukrotność limitu.
- **Sliding window** zamyka tę lukę — dokładnie za pomocą logu albo tanio za pomocą ważonego licznika.
- **Token bucket** dopuszcza naturalne serie, ograniczając zarazem tempo długoterminowe, dlatego jest domyślnym wyborem dla większości API.
- **Leaky bucket** wygładza ruch w równy strumień, gdy system za nim wymaga stałego tempa.

Najlepszy sposób, by naprawdę zrozumieć te metody, to je wypróbować. Skopiuj jedną z powyższych klas, wywołuj `allow()` w pętli z różnymi opóźnieniami i obserwuj, które żądania zostają odrzucone.
