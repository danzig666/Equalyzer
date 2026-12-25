Equalyzer 1.6.6 – helyi, párhuzamos poligonfelosztás
==================================================
Az Equalyzer mindkét felosztási módját ellenőriztük Windows alatt a
QGIS Desktop 4.4.0 (Auckland) magyar és angol felületén. Magyar nyelvű QGIS-ben
a bővítmény magyarul, minden más esetben angolul jelenik meg. A nyelv
módosítása után indítsd újra a QGIS-t.

Telepítés és használat
---------------------
QGIS bővítménykezelő → Telepítés ZIP-ből → Equalyzer_1.6.6.zip.
Nem kell előre kicsomagolni. Frissítés után indítsd újra a QGIS-t, hogy a
korábbi Python-modulok helyett biztosan az új változat töltődjön be.
A csomag egyetlen Equalyzer pluginmappát tartalmaz.

Jelölj ki poligonokat a forrásrétegen, válaszd a célterület vagy darabszám
szerinti felosztást, és rajzold meg az irányvonal két pontját. A kezdőoldal
kijelölése nem kötelező. Előnézet után a táblázat egy sorára kattintva a
megfelelő rész kiemelést kap. Az Alkalmazás az ellenőrzött geometriákat
új, ideiglenes rétegbe írja; megtartásához mentsd például GeoPackage-be.
Az eredeti réteg geometriája és attribútumai nem változnak.

Mi új az 1.6.6-ban?
-------------------
- Célterület módban megadható a legkisebb maradék. Az ennél kisebb maradék
  egyenletesen eloszlik a részek között. Alapesetben ki van kapcsolva.
- A program elveti azt a részt, amelyet a vágás után csak 1 mm-nél keskenyebb
  sáv tart össze. Korábban így lehetetlen felosztás is sikeresnek látszhatott.
- Elforgatott, elágazó poligonoknál a kerekítési törmelék már nem buktatja meg
  a helyes vágást.
- A natív tesztek a QGIS Desktop 4.4.1 linuxos változatán futottak le.
  Mind a 37 jelenlegi natív teszt lefutott Windows alatt is a QGIS 4.4.1
  Python-környezetében, és Linuxon a QGIS 3.44.17-tel, látható ablak nélkül.
  Windows alatt a bővítmény betöltése és kikapcsolása a QGIS Desktop 4.4.1-ben
  is rendben lezajlott.

Mi új az 1.6.5-ben?
-------------------
- Az előnézeti táblázat kitölti az ablak szélességét, és az ablakkal együtt nő.
- A sorszám csak egyszer jelenik meg. Az összetartozó gombok egymás mellé kerültek.
- Az értékek általában két tizedesjeggyel látszanak. A ≈0.00 jelzés nullára
  kerekített, de nem nulla eltérést jelent. A pontos érték az egérmutatóval
  a cellára állva olvasható. A célterület továbbra is nyolc tizedesjegyig adható meg.
- A számítás és az eredményréteg pontossága változatlan.

Mi új az 1.6.4-ben?
-------------------
- A felület, a súgószövegek és a hibaüzenetek nyelve a QGIS nyelvét követi.
- Német nyelvű QGIS-ben is ellenőriztük az angol felületet.
- Az angol útmutató képernyőképei közvetlenül a bővítményből készültek.

Mi új az 1.6.3-ban?
-------------------
- Az angol útmutató animáción, képernyőképeken és példákon mutatja be a felosztást.
- A QGIS 4.4.0 windowsos változatán mindkét felosztási módot ellenőriztük.
- A natív tesztek a QGIS nyelvének megfelelő területegységet ellenőrzik.

Mi új az 1.6.2-ben?
-------------------
- A QGIS-ben a bővítmény immár stabil kiadásként jelenik meg.
- A felosztási algoritmus az 1.6.1-es verzióhoz képest változatlan.

Mi új az 1.6.1-ben?
-------------------
- A teljes részek területét az eredetileg kért értékhez ellenőrzi a program.
- Az egy célterületnyi poligon kerekítési eltérés miatt nem lesz maradék.
- Többtagú elemeknél a tűrés részenként érvényesül.
- Lyukak két oldalán egyszerre is lehet vágni a többi ág leválasztása nélkül.
- A motor az elforgatott lyukakat stabilabban kezeli, az összeesett gyűrűket kihagyja.
- A szabályos alakzatokhoz kevesebb próbavágás, a fésűalakzatokhoz kevesebb memória kell.
- Web Mercator (EPSG:3857) forrásrétegnél a program figyelmeztet a területtorzításra.

Mi új az 1.6.0-ban?
------------------
A korábbi, gyors, teljes keresztmetszetű párhuzamos felosztás maradt az
első lépés. Amikor az nem ad megfelelő összefüggő részeket, automatikusan
elindul a helyi ágkezelés. Ehhez nincs új kapcsoló és nem kell előre
kijelölni az egyes ágakat.

A helyi vágás csak a kiválasztott ágon halad át, és annak meglévő határán
véget érhet: nem kötelező ugyanazzal a vágással a másik ágat is elvágni.
A motor a vetített töréspontok közötti topológiai eseményeket követi;
nem raszterezéssel és nem közelítő cellák összevonásával osztja a területet.
A monoton ágfolyosók két párhuzamos vágás közötti darabja is leválasztható,
amivel bizonyos belső lyukakat körülvevő alakzatok felosztása is megoldható.

Visszalépéses keresés vizsgálja az alternatív ágakat és vágási sorrendeket.
Nem csak a következő rész területét, hanem a teljes végső felosztást is
ellenőrzi. Hibás végső geometria esetén folytatja a keresést. Egy poligon
belső ágai NEM válnak külön bemeneti elemekké, és nem kapnak külön maradékot.

Változatlan, kötelező szabályok
------------------------------
Minden új osztóél egyenes, és a forrásréteg koordinátáiban a megadott
irányvonallal párhuzamos. Nincs eltérő szögű vágás, lépcsős összekötés,
mesterséges összekötő sáv vagy irányváltó beállítás. A kezdőoldal preferencia;
az ágkezelés a másik oldalról is kereshet, de más vágásszöget soha nem használ.

A területmérés kizárólag síkbeli: QgsGeometry.area(), a forrásréteg saját
koordinátaegységének négyzetében. EOV esetén az egység m². Láb alapú
rétegen a magyar QGIS láb², az angol QGIS ft² jelölést használ.
A projekt ellipszoidja, területegysége és megjelenítési vetülete ezt nem
befolyásolja. Nincs más mérési opció. Fok alapú forrást előbb valóban
exportálni kell megfelelő síkbeli vetületbe; a térkép vetületének átállítása
nem elegendő. Nagy koordináták esetén a belső számítás átmenetileg eltolt
origóval dolgozhat: ez nem vetületi átalakítás, nem forgatás és nem egységváltás.

Darabszám módban pontosan N, egyenként összefüggő, egyenlő területű rész a
cél minden kijelölt forráselemből. Célterület módban a teljes célterületű
részek mellett legfeljebb egy maradék marad eredetileg összefüggő bemeneti
poligononként. Az eredetileg különálló szigetek külön maradékot kaphatnak.
A belső megoldási sorrendtől függetlenül a maradék az adott eredeti komponens
részei után jelenik meg. Pontosan teljes célterületnél nincs maradékjelölés.

Legkisebb maradék (célterület módban, alapesetben kikapcsolva): az ennél
kisebb maradék egyenletesen eloszlik a saját poligonja részei között, így
minden rész kicsivel nagyobb lesz a célterületnél. Például egy 10 000,03 m²-es
telekből 2500 m²-es céllal és 1 m²-es küszöbbel négy darab 2500,0075 m²-es
rész lesz, 0,3 mm széles ötödik csík nélkül. Az egy célterületnél kisebb
poligon mindig egyben marad.

Ellenőrzés és numerikus kezelés
------------------------------
Ellenőrzésre kerül a darabszám, minden rész érvényessége, összefüggősége és
területe, a teljes lefedés, a túlnyúlás, az átfedés, az eredeti külső/belső
határ és az új osztóélek párhuzamossága. Az egyesített eredmény szigeteinek
és belső lyukainak száma sem változhat meg. Nem számít összefüggőnek az a
rész, amelyet a vágás után csak 1 mm-nél keskenyebb sáv tart össze. A
forráspoligon saját keskeny nyakait a program elfogadja.

A relatív részterületi tűrés 1e-7 (= 0,00001%). Apró területeknél korlátozott
abszolút kerekítési tűrés is érvényesül; a pontos auditértékek az eredményréteg
Equalyzer egyéni tulajdonságai között találhatók. A tűrés nem jelent engedélyt
szigetek elhagyására vagy a kért darabszám megváltoztatására.

A közös metszéspontok néhány lebegőpontos egységnyi eltérését a motor közös
csomópontozással rendezi. Az eredeti forrástöréspontokat védi, a többi pont
megengedett elmozdulását koordinátaléptékből számított, szigorú numerikus
korlát fogja meg. Nincs koordinátarácsra kerekítés vagy általános bufferelés.
Ezután az összes területi, topológiai, határ- és irányellenőrzés újra lefut.
Az audit a legnagyobb elmozdulást és annak korlátját is rögzíti.

Keresési alaposság és korlátok
-----------------------------
Az 1–5 alapossági fokozat a keresési keretet és a vizsgált ágkombinációkat
növeli, nem a sikeres eredmény elfogadott pontatlanságát. Alapérték: 3.
Összetett sikertelen esetnél 4 vagy 5 próbálható. A háttérfeladat a
„Számítás megszakítása” gombbal leállítható.

Ez korlátos keresés, nem minden lehetséges felosztást felsoroló matematikai
bizonyítás. A keresési keret elfogyása nem bizonyít geometriai lehetetlenséget.
Egy adott irány, célterület és összefüggőségi elvárás együtt ténylegesen is
lehet teljesíthetetlen. Nem készül hibás vagy részleges eredmény, és ilyenkor
sem változik meg a vágásirány. A hibajelzés megkülönbözteti a számítási keret
elérését a megfelelő felosztás eredménytelen keresésétől.

Továbbra is 2D egyenes szakaszú poligonok kezelhetők. Z/M- vagy íves
geometriát a plugin nem alakít át csendben. Egy poligonból legfeljebb
10 000, egy művelettel legfeljebb 50 000 rész készülhet.

Előnézet és kiemelés
-------------------
A táblázatban kattintás vagy nyílbillentyűs sorváltás emeli ki a megfelelő
részt erős sárga körvonallal és kitöltéssel. Nem ugrik el a térképnézet.
Paraméterváltozáskor, törléskor és bezáráskor a kiemelés is eltűnik.
A korábbi SVG toolbarikonok megmaradtak. A táblázat Módszer oszlopában a
helyi ágkezelést használó felosztás „párhuzamos · helyi” jelölést kap.
Az előnézet és a táblázat az első 1000 részt mutatja, az ellenőrzés és az
Alkalmazás viszont minden kiszámolt részt kezel.

Tesztek és futtatási környezet
-----------------------------
A QGIS Desktop 4.4.0 windowsos változatán a tároló mind a 31 natív tesztje
sikeresen lefutott magyar és angol felületen is. A hat vetületi rendszerben
vizsgált 144 szintetikus esetből 132 a várt felosztást adta, 12 lehetetlen
felosztást pedig helyesen elutasított a program. A teszt a fok alapú
források elutasítását és egy elforgatott poligon öt eltolását is ellenőrzi.

Az asztali alkalmazásban az eszköztárból indítottuk a felosztást,
megrajzoltuk az irányvonalat, majd az előnézetben kijelöltünk egy sort
és az Alkalmazás gombra kattintottunk.
- Darabszám szerint EOV-ban (EPSG:23700) négy, egyenként 2400 m²-es rész készült.
- Célterület szerint az EPSG:2263 vetületben négy teljes rész és egy maradék készült.
Mindkét eredmény megegyezett az előnézettel. A forrás geometriája és
attribútumai változatlanok maradtak. A futtatási napló a tárolóban
a tests/reports/qgis_4_4_windows.txt fájlban található.

Az 1.6.2-es ZIP-ben lévő teszt az angol ft² feliratot várja, ezért a
magyar láb² jelölésnél tévesen hibát jelezhet. A tárolóban javított teszt
az egységet és a QGIS nyelvének megfelelő feliratot is ellenőrzi.
A területszámítás változatlan.

A korábbi tesztek QGIS 3.40.6 alatt (Debian, WSL), illetve Windows alatt
Shapely/GEOS használatával futottak. A naplók a tests/reports mappában vannak.

A bővített tesztcsaládok között vannak többágú/fésűs, U-, H-alakú, egy- és
kétlyukú poligonok, többtagú bemenetek, eltérő szögek és koordinátaléptékek,
maradékkezelés, megszakítás, számítási keret és szándékosan hibás eredmények.
A kapott irreguláris példa kizárólag regressziós tesztadatként szerepel:
a számítási kód sem a koordinátáit, sem a darabszámát nem tartalmazza.

Natív QGIS-teszt a QGIS Python-konzoljában:

    from Equalyzer.tests.qgis_smoke_test import run
    run(iface)

A teszt visszaállítja a mentett plugin- és
projektbeállításokat; a forrásrétegeket nem írja. A metadata betöltési
tartománya 3.16–4.99, nem futtatással igazolt általános kompatibilitásígéret.

QGIS nélküli tesztek (csak ezekhez kell Shapely):

    python -m Equalyzer.tests.test_regression
    python -m Equalyzer.tests.test_branches
    python -m Equalyzer.tests.test_precision

A plugin használatához NEM kell külön Shapely-t telepíteni.
