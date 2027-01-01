# Memebot

Bot de meme coins na Solana em **modo simulação**: preços reais, dinheiro fictício.
Não tem acesso a carteiras nem envia transações.

## Usar

Precisa de Python 3.9 ou superior, sem instalar mais nada.

```bash
cd memebot
python3 bot.py run          # corre até Ctrl+C
python3 bot.py run --once   # um único ciclo
python3 bot.py report       # resultados
python3 -m unittest         # testes
```

Com o bot a correr, abre `dashboard.html` no browser para veres o painel. Atualiza-se
sozinho.

O estado fica em `state.json` e o histórico em `trades.csv`. Para recomeçar do
zero, apaga os dois.

## Estratégia

1. **Procura** tokens em destaque na DexScreener.
2. **Filtra** por liquidez, volume, idade, subida moderada e rácio compras/vendas.
3. **Verifica** no RugCheck. Com risco grave, ou sem resposta, não compra.
4. **Compra** 2% do capital, no máximo 5 posições ao mesmo tempo.
5. **Vende** com:
   - stop loss a -15%
   - metade a +30%, e o resto com trailing stop de 15%
   - 2 horas de duração máxima
   - queda de 40% na liquidez
6. **Pára de comprar** até ao dia seguinte (UTC) se perder 5% num dia.

Tudo isto se ajusta em `config.json`.

## Limitações

- Os valores de `config.json` são pontos de partida, não foram otimizados nem
  validados com dados históricos.
- A simulação inclui comissões, slippage e impacto no preço, mas não transações
  falhadas, MEV nem bots mais rápidos. Os resultados reais tendem a ser piores.
- Os preços são lidos a cada 20 segundos. Num *rug pull* o preço pode cair muito
  abaixo do stop loss antes da leitura seguinte.
- Os tokens em destaque na DexScreener são muitas vezes promoção paga.
- A maioria das meme coins acaba perto de zero. Não é aconselhamento financeiro.
