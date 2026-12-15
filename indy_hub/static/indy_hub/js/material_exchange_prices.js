/* Data attributes and the paste API use decimal points. Keep all six decimal
 * places of the server price until the entire order is rounded up to ISK. */
window.IndyHubExchangePrices = (() => {
    const scale = 1000000n;

    function parsePrice(value) {
        const match = /^(\d+)(?:\.(\d{1,6}))?$/.exec(String(value));
        if (!match) {
            throw new RangeError('Invalid Material Exchange price');
        }
        return BigInt(match[1]) * scale + BigInt((match[2] || '').padEnd(6, '0'));
    }

    function formatNumber(amount) {
        const locale = window.getIndyHubLocale();
        const whole = (amount / scale).toLocaleString(locale);
        // Only the fraction passes through Number, even for very large prices.
        const fraction = new Intl.NumberFormat(locale, {
            minimumFractionDigits: 2, maximumFractionDigits: 6
        }).formatToParts(Number(amount % scale) / Number(scale));
        return whole + fraction.filter(part => part.type === 'decimal' || part.type === 'fraction')
            .map(part => part.value).join('');
    }

    function formatWholeISK(amount) {
        return ((amount + scale - 1n) / scale).toLocaleString(window.getIndyHubLocale());
    }

    return { parsePrice, formatNumber, formatWholeISK };
})();
