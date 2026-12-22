# Forum post (draft)

Fill in what is between < >, add two screenshots (the tab *Overzicht* and the plan on *Nu*), and stay honest about
what is tested.

## Nederlands

**Titel: Laadplanner: je Marstek laten laden op de goedkoopste uren, zelf gehost en gratis (met of zonder Homey)**

Ik heb twee Marstek Venus E 3.0 en een dynamisch contract, en wilde dat ze zelf laden als stroom goedkoop is en leveren
als het duur is, zonder cloud. Daar is Laadplanner uit gekomen. Het is open source en gratis.

Wat het doet:
- maakt elk kwartier een plan voor 72 uur, op basis van stroomprijzen, zon en je eigen verbruik;
- laadt, wacht of volgt je huis, en houdt rekening met je hoofdzekering, je reserve en vorst;
- laat op je telefoon zien wat je accu's doen en wat het oplevert.

Installeren is één commando op een NAS, Raspberry Pi of mini-pc. Daarna helpt een wizard je verder; een Marstek Venus E is
al ingevuld. Alles begint als proef: er wordt niets aangestuurd tot je dat zelf aanzet.

Eerlijk over de status:
- **Met Homey** draait het bij mij dagelijks, op firmware 148.
- **Zonder Homey** (rechtstreeks via de Local API) is het gebouwd en getest tegen een nagebootste Marstek, maar nog
  niet op een echte. Daar zoek ik testers voor. Je begint in proef en kijkt eerst alleen mee.
- Andere accu's kunnen via een eigen driver; daar is een voorbeeld voor.

Wat het oplevert hangt af van je contract en verbruik. Ik beloof geen bedrag; in het dashboard zie je je eigen cijfers.
Gebruik is op eigen risico.

Code en uitleg: https://github.com/stijnvandepol/laadplanner

Ik hoor graag wat er misgaat, en vooral met welke accu en firmware.

## English

**Title: Laadplanner: charge your Marstek in the cheapest hours, self-hosted and free (with or without Homey)**

I have two Marstek Venus E 3.0 and a dynamic contract, and wanted them to charge when power is cheap and deliver when it
is expensive, without a cloud. That became Laadplanner. It is open source and free.

It plans 72 hours ahead every quarter of an hour from prices, sun and your own consumption, and respects your main fuse,
your reserve and frost. One command installs it on a NAS, Raspberry Pi or mini PC, and a wizard does the rest. Everything
starts on trial: nothing is commanded until you switch that on.

Honest status: **with Homey** it runs daily at my home on firmware 148. **Without Homey** (straight over the Local API) it
is tested against an imitation of a Marstek, not on a real one yet; I am looking for testers. Prices and tax are Dutch.
At your own risk.

https://github.com/stijnvandepol/laadplanner
