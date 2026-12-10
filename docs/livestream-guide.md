# Livestream-avond draaien: handleiding voor de regie-pagina

Deze handleiding is voor degene die een livestream-avond alleen draait:
loterijen trekken, een veiling leiden en achteraf de prijzen afhandelen.
Alles gebeurt via de Django admin op `https://appadmin.houseofbeers.nl/admin/`.

**Belangrijk om te weten voordat je begint:** de admin-interface zelf
(knoppen als "Add event", "Save", kolomkoppen, dropdown-opties) staat in het
Engels. Alleen de regie-pagina zelf, de hulpteksten onder de invoervelden en
de fieldset-koppen (Basis, Status, Loting, Intern) zijn in het Nederlands
vertaald. Deze handleiding is in het Nederlands geschreven, maar benoemt
steeds het exacte Engelse schermlabel zodat je weet waar je op moet klikken.

De regie-pagina (`/admin/events/event/<id>/regie/`) is sinds de laatste
update de enige plek waar je tijdens de avond iets doet: event live zetten,
loterijen trekken, veiling draaien, leden uitsluiten en prijzen afhandelen.
Je komt er via de knop **Regie** op de Events-lijst in de admin.

---

## Toegang voor een vervangende operator

Draait iemand anders de avond (bijvoorbeeld omdat je er zelf niet bent), dan
heeft die persoon een admin-account nodig met **Staff status** aan. De
regie-pagina zelf controleert niets meer dan dat; elke knop erop controleert
wel een eigen rechtenvinkje. Geef daarom geen superuser, maar een groep.

**Maak de groep eenmalig aan:** Admin → **Authentication and Authorization**
→ **Groups** → **Add group**, naam `Livestream-operator`, en zet precies deze
rechten in **Chosen permissions**:

| Zoek in de lijst op | Vink aan | Waarvoor nodig |
|---|---|---|
| `events \| event` | Can view event, Can change event | **Zet live**, **Beëindig**, leden uitsluiten |
| `events \| raffle` | Can view, **Can add**, Can change raffle | Loterij aanmaken op regie, trekken, beleid, winnaars afhandelen |
| `events \| auction item` | Can view, Can change auction item | Veilingitem activeren en sluiten, afhandeling, factuur |

`Can add raffle` is echt nodig: zonder dat recht kan de operator tijdens de
avond geen loterij meer bijmaken op de regie-pagina.

**Geef de persoon toegang:** Admin → **Users** → de gebruiker → **Staff
status** aanvinken, en onder **Groups** de groep `Livestream-operator`
toevoegen. Zet **Superuser status** uit.

Wat *niet* nodig is: rechten op loyalty, users of orders. Een puntenprijs
wordt uitgekeerd door de trekking zelf, dus `events | raffle: change` dekt dat
al.

### Twee dingen om te weten voordat je dit uitdeelt

1. **Staff status alleen geeft al toegang tot de Puntentool, de Campagne
   Studio en het analytics-dashboard.** Die drie controleren bewust alléén of
   iemand staff is en negeren de rechtenvinkjes. Je kunt ze dus niet met
   permissies dichtzetten: een vervangende operator kan ook handmatig punten
   toekennen en campagnes starten. Spreek dat af, of laat het als code-wijziging
   oppakken (de gates zitten in `loyalty/admin.py`, `analytics/admin.py` en
   `loyalty/points_tool_views.py`).
2. **De knop "Verstuur factuur" in Afhandeling stuurt een echte e-mail naar de
   klant.** Die zit in dezelfde rechten als de rest van de afhandeling, dus de
   operator kan hem indrukken. Benoem dat expliciet als iemand voor het eerst
   een avond draait.

**Na de avond:** haal **Staff status** weer weg als het een eenmalige
vervanging was. De groep mag blijven staan voor de volgende keer.

---

## Voorbereiding (dagen vooraf)

1. Ga naar **Admin** → **Events** → **Events** en klik rechtsboven op
   **Add event**.
2. Het formulier heeft vier secties (fieldsets):
   - **Basis**: Title, Description, Event type, Scheduled at, Youtube url,
     Image url.
     - **Event type** is een Engelse dropdown: Livestream, Auction, Tasting,
       Release Review, Sale. Dit bepaalt alleen hoe de kaart in de app
       getoond wordt, niet wat je op de regie-pagina kunt doen: loterijen en
       veiling werken altijd, ongeacht het gekozen type.
     - **Scheduled at** is puur informatief voor de app-kaart. Het event gaat
       niet automatisch live op dat tijdstip, dat doe je straks zelf met een
       knop.
   - **Status**: laat dit op **Scheduled** staan. De hulptekst onder dit veld
     zegt het met zoveel woorden: normaal wissel je status via de knoppen op
     de regie-pagina, niet hier.
   - **Loting**: hier staat **Exclude past winners** (aangevinkt =
     standaard, iemand die al eens gewonnen heeft in dit event kan niet
     nog eens winnen) en **Excluded users** (leden die nooit kunnen winnen,
     bijvoorbeeld de presentator zelf, maar die wel als kijker meetellen).
   - **Intern**: technische velden, nooit aanraken.
3. Voeg daarna loterijen en veilingitems toe. Dat kan nu op twee plekken:
   - **Inline op dit formulier**, onder **Raffles** en **Auction items**
     ("Add another Raffle" / "Add another Auction item"). Handig als je
     alles in één keer wilt invoeren voordat de avond begint.
   - **Op de regie-pagina zelf**, via "+ Nieuwe loterij" of "+ Nieuw
     veilingitem". Handig als je tijdens de avond nog iets wilt toevoegen.
4. Bij een loterij vul je in: **Prize name**, **Num winners**, **Winner
   policy**, **Points award** en **Fulfillment type**, plus eventueel
   **Winner price**. Let op de koppeling tussen deze drie velden, de
   admin blokkeert een foute combinatie bij het opslaan:
   - **Fulfillment type = "Loyalty points"** vereist een **Points award**
     groter dan 0.
     - **Fulfillment type = "Shopify product on order"** vereist een
     ingevulde **Winner price** (0 mag, voor een gratis prijs, maar leeg
     laten mag niet).
   - **Fulfillment type = "Manual (WhatsApp/pickup)"** gebruikt geen van
     beide velden: laat Points award op 0 en Winner price leeg.
   - Deze drie opties ("Manual (WhatsApp/pickup)", "Shopify product on
     order", "Loyalty points") staan zelf ook in het Engels in de dropdown.
5. Bij een veilingitem vul je in: Title, Brewery, Size, Image url, Starting
   price en Min increment (de minimale verhoging per nieuw bod, in euro's).
6. Veilingitems kunnen ook van buitenaf binnenkomen: het WhatsApp-systeem kan
   een item rechtstreeks naar een geplande of live event pushen via de knop
   "Push naar app" bij een beer-announcement. Zo'n item komt gewoon in de
   lijst op de regie-pagina terecht, je hoeft het niet zelf aan te maken.
7. Klik op **Save**.

Checklist een paar dagen vooraf:
- Event aangemaakt, met het juiste Event type en Scheduled at.
- YouTube-URL ingevuld (als er een livestream aan vast hangt).
- Alle loterijen toegevoegd, met Fulfillment type en Points award/Winner
  price goed op elkaar afgestemd.
- Alle veilingitems toegevoegd, met een Starting price.
- Leden die niet mogen winnen (presentator, personeel) staan in Excluded
  users of worden op de avond zelf via de regie-pagina uitgesloten.

---

## Vlak voor de stream

1. Start eerst je YouTube-livestream (via YouTube Studio of je
   streamsoftware). Het systeem embed alleen de video, het start niets voor
   je.
2. Ga naar de Events-lijst in de admin en klik op **Regie** naast je event.
   Je komt op `/admin/events/event/<id>/regie/`.
3. Boven aan de regie-pagina zie je nu een knop **Zet live** (in het
   Nederlands, want dit stukje interface is het custom regie-sjabloon). Klik
   erop en bevestig het popup-vraagje.
4. De status rechts van de titel verandert. Let op: deze status zelf toont
   het Engelse woord **Scheduled**, **Live** of **Ended**, ook al staat de
   rest van de pagina in het Nederlands. Zie je "Live" staan, dan is het
   event zichtbaar in de app en kunnen leden "Join Live" tikken.
5. Check meteen de teller **Kijkers nu** rechts boven de tabel. Als die na
   een paar minuten nog op 0 staat terwijl er wel mensen in de app zouden
   moeten zitten, is er iets mis met de polling, niet met je configuratie.
6. Loop nog even de lijst met loterijen en veilingitems langs: staan de
   prijsnamen en startbedragen goed, is niemand die niet mag winnen per
   ongeluk nog niet uitgesloten.

---

## Tijdens de stream

### Loterij draaien

De tabel boven op de regie-pagina toont per loterij: Prijs, Winnaars
(aantal), Punten, Winnaar-beleid en Resultaat.

1. **Kondig de trekking ongeveer een minuut vooraf aan** op de stream. Alleen
   kijkers die in de afgelopen 90 seconden hebben gepolld (app open, scherm
   aan) tellen mee. Een telefoon die op slot gaat, stopt met pollen, dus wie
   net z'n scherm doofde doet na 90 seconden niet meer mee. De teller
   **trekbaar** naast Kijkers nu laat precies zien hoeveel mensen op dit
   moment meedoen.
2. Kies, als de loterij meer dan 1 winnaar heeft, tussen **Trek 1** (één
   winnaar uit deze loterij) en **Trek alle (N)** (alle resterende plekken in
   één keer). Heeft de loterij maar 1 winnaar, dan zie je alleen **Trek nu**.
3. Je krijgt een bevestigingspopup met de naam van de prijs. Bevestigen start
   de trekking, de knop wordt daarna even uitgeschakeld zodat een dubbelklik
   niet per ongeluk twee keer trekt.
4. De winnaar(s) komen in de kolom **Winnaars** te staan met een trofee-icoon.
   Bij een loterij met Fulfillment type "Loyalty points" worden de punten op
   dat moment al automatisch bijgeschreven, je hoeft daar verder niets voor
   te doen.
5. Je kunt het **Winnaar-beleid** van een loterij nog aanpassen zolang die
   op "Pending" staat, via de dropdown in die kolom. De keuzes heten (in het
   Engels) **Event default**, **Exclude past winners** en **Everyone can
   win**.

### Veiling draaien

De tweede tabel ("Veiling") toont per item: Item, Startbod, Huidig bod en
Status. Er kan maar één item tegelijk actief zijn.

1. Klik op **Activeer** bij het item dat nu aan de beurt is. Een eventueel
   ander actief item valt automatisch terug naar "Pending".
2. Leden bieden zelf in de app, in hele euro's, minimaal het startbod of het
   huidige bod plus de minimumverhoging. Je hoeft zelf geen bod te noteren,
   de pagina pollt elke 10 seconden en toont het huidige hoogste bod en de
   bieder live naast het item.
3. Als je klaar bent met bieden, klik op **Sluit veiling**. Dit maakt
   automatisch de hoogste bieder winnaar, zet de status op "Sold" en stuurt
   die winnaar een melding in de app. Je kiest zelf niets, de knop doet het
   op basis van het hoogste bod.
4. Is er geen enkel bod binnengekomen, dan zet "Sluit veiling" het item
   terug naar "Pending" met een waarschuwing. Je kunt het later opnieuw
   activeren.
5. Herhaal voor het volgende item.

Je kunt tijdens de avond ook nog nieuwe loterijen of veilingitems toevoegen
via de formulieren onderaan elke tabel ("+ Nieuwe loterij" /
"+ Nieuw veilingitem"), ze verschijnen direct in de lijst.

### Leden uitsluiten tijdens de avond

Onder **Uitgesloten van loting** kun je op naam of e-mailadres zoeken en een
lid direct uitsluiten. Getypte tekst van 2 of meer tekens geeft een lijst met
klikbare namen (met gemaskeerd e-mailadres, zoals `j***@example.com`), zodat
je niet op een volledig e-mailadres hoeft te gokken. Uitgesloten leden tellen
nog wel mee als kijker, maar komen niet meer in het namenrad.

---

## Na afloop

### Event beëindigen

Zodra de stream klaar is, klik je op de regie-pagina op **Beëindig event**.
Dit zet de status op "Ended" en het event verdwijnt uit het app-startscherm.

### Afhandeling (prijzen naar de winnaars)

Onder de kop **Afhandeling** op de regie-pagina staat één blok per loterij
met winnaars en per verkocht veilingitem. Dit vult zich pas zodra er
daadwerkelijk getrokken of verkocht is. De stappenindicator per winnaar
toont 5 bolletjes: **Product → Bestelling → Factuur → Betaald →
Afgehandeld**.

Voor een loterij met Fulfillment type "Loyalty points" staat hier alleen een
groen vinkje: de punten zijn al bij de trekking bijgeschreven, er is niets
verder te doen.

Voor een prijs met Fulfillment type "Shopify product on order" of een
verkocht veilingitem doorloop je deze stappen:

1. **Maak Shopify-product** (knop toont het bedrag erbij, bijvoorbeeld "Maak
   Shopify-product (€25.00)", met een punt, niet een komma: het bedrag wordt
   niet naar Nederlandse notatie vertaald). Dit maakt één keer een unlisted
   Shopify-product voor deze prijs. Bij een loterij met meerdere winnaars
   gebeurt dit maar één keer voor de hele loterij, niet per winnaar.
2. Per winnaar: **Voeg toe aan bestelling** zet het product op een (nieuwe of
   bestaande) draft order van die klant. Heeft de loterij meerdere winnaars,
   dan kun je ook **Alles toevoegen aan bestellingen** gebruiken om dit in
   één klik voor iedereen te doen.
3. Heeft de prijs een bedrag (Winner price of final_price > 0), dan kun je
   daarna **Stuur factuur** klikken om de klant een betaallink te mailen.
   Een gratis prijs (prijs = 0) heeft geen factuurstap nodig.
4. De knop **Check betalingen (N open)** vraagt Shopify of openstaande
   facturen inmiddels betaald zijn. Dit draait toch elke nacht automatisch,
   de knop is er voor als je het zelf meteen wilt weten.
5. Zodra een winnaar de prijs echt heeft (afgehaald, verzonden, betaald),
   klik je op **markeer afgehandeld**. Dit is de enige stap die je altijd
   handmatig doet, het systeem weet niet wanneer iets fysiek is overhandigd.
   Per ongeluk geklikt? De link verandert dan in **maak ongedaan**.

### Exports

- **Winnaars van loterijen**: ga naar **Events** → **Events**, selecteer je
  event(en) en kies de actie **"Export ALL raffle winners of selected events
  as CSV"**. Je kunt ook naar **Events** → **Raffle winners** gaan, daar
  filteren en de actie **"Export selected winners as CSV"** gebruiken. Beide
  geven een CSV met e-mailadres, naam, Shopify-klant-ID (indien gekoppeld) en
  of de winnaar al een "je hebt gewonnen"-melding kreeg.
- **Veilingresultaten**: ga naar **Events** → **Auction items**, selecteer
  de verkochte items en kies **"Export selected items as CSV"**. Je krijgt
  item, startprijs, eindprijs, winnaar-e-mail en naam.
- **Chatlog**: op de Events-lijst, selecteer precies één event en kies de
  actie **"Export chat CSV"**.

---

## Problemen oplossen

**Trekking meldt "geen kijkers in de afgelopen 90s"**
De loterij blijft dan open, je kunt gewoon later opnieuw trekken. Oorzaken:
niemand heeft de app-stream-pagina open met het scherm aan, of iedereen die
openstaat is al uitgesloten (eerdere winnaar bij een loterij met "Exclude
past winners", of op de uitsluitlijst staand). Check eerst de teller
**trekbaar** naast Kijkers nu: staat die op 0 terwijl Kijkers nu wel hoger
is, dan is uitsluiting de oorzaak, niet afwezigheid.

**Kondig een trekking altijd ongeveer een minuut vooraf aan.** Wie net zijn
telefoon op slot heeft gedaan, stopt met pollen en is na 90 seconden niet
meer trekbaar, ook al kijkt hij nog gewoon mee.

**Winnaar blokkeert bij "Voeg toe aan bestelling"**
De foutmelding noemt dan een ontbrekende Shopify-koppeling. Vraag de winnaar
in de app naar **Instellingen** te gaan en op **Sync Shopify** te tikken.
Kan dat niet, koppel het account handmatig via de link naar de
gebruikersadmin die in de foutmelding staat.

**Een loterij met Fulfillment type "Loyalty points" lijkt niets te doen op
de Afhandeling-pagina**
Dat is geen fout. De punten worden op het moment van trekken toegekend, niet
later. Het enige wat je op de Afhandeling-pagina ziet is een groen vinkje
ter bevestiging.

**Verwarring over "Livestream-loterij" versus de campagneloterij**
In deze admin heet het model **Livestream-loterij** (zo staat het ook in het
linkermenu onder Events). Dit is een andere loterij dan de "campagneloterij"
in Campaign Studio. Ze delen geen gegevens: een winnaar van de ene telt niet
mee bij de andere, en instellingen van de ene werken niet door in de andere.

**Status op de regie-pagina staat in het Engels**
Je ziet "Scheduled", "Live" of "Ended" staan, ook al is de rest van de
regie-pagina Nederlands. Dat is geen fout, de statuswaarden zelf zijn nooit
vertaald.

**Verkeerde winnaar getrokken bij een loterij**
Ga naar **Events** → **Raffles**, selecteer de loterij en gebruik de actie
**"Reset ALL winners for selected raffles' events"**. Dit wist alle winnaars
van het hele event (niet alleen die ene loterij) en zet alle loterijen van
dat event terug op "Pending". Trek daarna opnieuw via de regie-pagina.

**Veilingitem verschijnt niet in de app**
Controleer of je echt op **Activeer** hebt geklikt op de regie-pagina. Alleen
een item met status "Active" is zichtbaar voor kijkers, en er kan maar één
tegelijk actief zijn.

**Dubbelklik op Trek nu / Sluit veiling**
Geen probleem. De knop wordt na de eerste klik even uitgeschakeld en de
backend trekt of sluit nooit twee keer voor dezelfde loterij of hetzelfde
item.

**Factuur versturen lukt niet**
De prijs staat dan nog wel op de draft order, die stap gaat niet verloren.
Probeer **Stuur factuur** gewoon opnieuw, dat is altijd veilig.
