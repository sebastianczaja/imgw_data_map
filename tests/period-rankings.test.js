const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const functionOnly = name => {
    const start = source.indexOf(`function ${name}(`);
    return source.slice(start, source.indexOf('\n}', start) + 2);
};
const context = vm.createContext({
    availableDates: [],
    rankingParameterDefinitions: [
        { key: 'Ta', shortName: 'Ta', unit: '°C' },
        { key: 'Tavg', shortName: 'Tavg', unit: '°C' },
        { key: 'Tg', shortName: 'Tg', unit: '°C' },
        { key: 'Precip_24h', shortName: 'Precip_24h', unit: 'mm' },
        { key: 'Tmin', shortName: 'Tmin', unit: '°C' }
    ],
    rankingPeriodType: 'monthly',
    rankingPeriodValue: '',
    rankingPeriodMapLayer: null,
    map: null,
    L: null,
    document: { getElementById: () => ({ value: '2026-02-01' }) },
    escapeHtml: value => String(value),
    formatValue: value => String(value),
    formatStationPopupValue: (label, value, suffix) => `<p>${label}: ${value ?? 'Brak danych'}${suffix}</p>`,
    getLabelScaleColor: () => '#fff000',
    getTemperatureStyle: () => ({ bg: '#ff0000' }),
    getMarkerStatus: () => 'active',
    precipLabelScale: [],
    windLabelScale: [],
    getRoundedNumericValue(value, decimals = 1) {
        if (value == null || value === '' || !Number.isFinite(Number(value))) return null;
        return Number(Number(value).toFixed(decimals));
    }
});
vm.runInContext([
    'createPeriodMetric',
    'addPeriodMetric',
    'getPeriodMetricValue',
    'aggregatePeriodRankingDocuments',
    'aggregatePeriodRankingEntries',
    'countPeriodRankingStations',
    'getRankingPeriodOptions',
    'getRankingParametersForPeriod',
    'updateRankingParameterSelect',
    'updateRankingPeriodControls',
    'getMarkerStyle',
    'shouldHighlightPeriodTemperatureMinimum',
    'getPeriodMapMarkerStatus',
    'updatePeriodRankingMapVisibility',
    'renderPeriodRankingMap',
    'renderPeriodRankingTable',
    'getRankingPeriodRange'
].map(functionOnly).join('\n'), context);

function feature(id, name, properties, coordinates = null) {
    return {
        geometry: coordinates ? { type: 'Point', coordinates } : null,
        properties: { Station_id: id, Station_name: name, ...properties }
    };
}

test('period rankings calculate temperature, precipitation, and wind statistics without double-counting rain', () => {
    const stations = new Map();
    const documents = [
        { features: [feature('1', 'Alfa', {
            Elevation: 100,
            Tmin: 3, Tmax: 20, Tmin_hour: 2, Tmax_hour: 21, Tg: 10,
            Precip_24h: 2, Wind_max: 5,
            Hourly: {
                '10': { Ta: 10, Precip: 0.5, Wind_avg: 1, Wind_max: 2 },
                '11': { Ta: 12, Precip: 1, Wind_avg: 3, Wind_max: 4 }
            }
        })] },
        { features: [feature('1', 'Alfa', {
            Elevation: 100,
            Tmin: 1, Tmax: 22, Tmin_hour: 0, Tmax_hour: 23, Tg: 12,
            Precip_24h: 1, Wind_max: 4,
            Hourly: {
                '10': { Ta: 14, Precip: 0.25, Wind_avg: 2, Wind_max: 3 },
                '11': { Ta: 16, Precip: 0.75, Wind_avg: 4, Wind_max: 2 }
            }
        })] }
    ];

    context.aggregatePeriodRankingDocuments(documents, stations);
    const temperature = context.aggregatePeriodRankingEntries(stations, 'Ta')[0];
    assert.equal(temperature.temperature, 13);
    assert.equal(context.aggregatePeriodRankingEntries(stations, 'Tmin')[0].temperature, 1);
    assert.equal(context.aggregatePeriodRankingEntries(stations, 'Tmax')[0].temperature, 22);
    assert.equal(context.aggregatePeriodRankingEntries(stations, 'Precip_24h')[0].temperature, 3);
    assert.equal(context.aggregatePeriodRankingEntries(stations, 'Wind_avg')[0].temperature, 9);
    assert.equal(context.aggregatePeriodRankingEntries(stations, 'Wind_max')[0].temperature, 18);
    assert.equal(temperature.precipitation, 3);
    assert.equal(temperature.wind, 18);
});

test('monthly period bounds include leap days', () => {
    const period = context.getRankingPeriodRange('monthly', '2024-02');
    assert.equal(period.startDate, '2024-02-01');
    assert.equal(period.endDate, '2024-02-29');
    assert.equal(period.expectedDays, 29);
});

test('period coverage counts data days for each ranking metric', () => {
    const stations = new Map();
    const documents = [
        { features: [
            feature('full', 'Pełna', {
                Status: 'ACTIVE',
                Activity_check_failed: true,
                Precip_24h: 1,
                Wind_max: 2,
                Hourly: { '10': { Ta: 10, Wind_max: 2, Wind_avg: 1 } }
            }, [19, 52]),
            feature('sparse', 'Niepełna', {
                Precip_24h: 4,
                Wind_max: 5,
                Hourly: { '10': { Ta: 4, Wind_max: 5, Wind_avg: 2 } }
            })
        ] },
        { features: [feature('full', 'Pełna', {
            Precip_24h: 2,
            Wind_max: 3,
            Hourly: { '10': { Ta: 12, Wind_max: 3, Wind_avg: 3 } }
        })] }
    ];
    context.aggregatePeriodRankingDocuments(documents, stations);
    const entries = context.aggregatePeriodRankingEntries(stations, 'Tavg', 4);
    const full = entries.find(entry => entry.stationId === 'full');
    const sparse = entries.find(entry => entry.stationId === 'sparse');
    assert.equal(full.temperatureCoverage, 0.5);
    assert.equal(full.precipitationCoverage, 0.5);
    assert.equal(full.windCoverage, 0.5);
    assert.equal(full.status, 'ACTIVE');
    assert.equal(full.activityCheckFailed, true);
    assert.equal(full.coordinates.join(','), '19,52');
    assert.equal(sparse.temperatureCoverage, 0.25);
    assert.equal(sparse.precipitationCoverage, 0.25);
    assert.equal(sparse.windCoverage, 0.25);
});

test('period station count includes partial coverage and excludes entries without selected data', () => {
    assert.equal(context.countPeriodRankingStations([
        { temperature: 0, temperatureCoverage: 0.5 },
        { temperature: 4, temperatureCoverage: 0.1 },
        { temperature: null, precipitation: 3, temperatureCoverage: 0 },
        { temperature: NaN }
    ]), 2);
});

test('monthly period rankings keep 50-99% data eligible and style below-50% rows last', () => {
    const body = { innerHTML: '' };
    const container = {
        querySelector(selector) {
            return selector === '[data-ranking="temperature"]'
                ? body
                : { textContent: '', setAttribute() {} };
        }
    };
    const entries = [
        { stationId: 'low-high', station: 'Niska maksimum', elevation: 10, temperature: 100, temperatureCoverage: 0.49 },
        { stationId: 'threshold', station: 'Granica', elevation: 20, temperature: 2, temperatureCoverage: 0.5 },
        { stationId: 'good', station: 'Dobra', elevation: 30, temperature: 3, temperatureCoverage: 0.75 },
        { stationId: 'low-low', station: 'Niska minimum', elevation: 40, temperature: -100, temperatureCoverage: 0.25 },
        { stationId: 'rain-only', station: 'Tylko opady', elevation: null, temperature: null, temperatureCoverage: 0 }
    ];

    context.renderPeriodRankingTable(
        container,
        'temperature',
        entries,
        'temperature',
        '°C',
        'temperature',
        { sort: 'value', direction: 'highest' },
        true
    );
    assert.deepEqual(
        [...body.innerHTML.matchAll(/data-station-id="([^"]+)"/g)].map(match => match[1]),
        ['good', 'threshold', 'low-high', 'low-low']
    );
    assert.match(body.innerHTML, /class="ranking-value ranking-value-temperature ranking-value-highlight">3°C/);
    assert.match(body.innerHTML, /class="ranking-value ranking-value-temperature ranking-value-lowest-highlight">2°C/);
    const mediumCoverageRows = [...body.innerHTML.matchAll(/<tr class="ranking-medium-coverage"[^>]*>.*?<\/tr>/g)].map(match => match[0]);
    assert.equal(mediumCoverageRows.length, 2);
    const lowCoverageRows = [...body.innerHTML.matchAll(/<tr class="ranking-very-low-coverage"[^>]*>.*?<\/tr>/g)].map(match => match[0]);
    assert.equal(lowCoverageRows.length, 2);
    for (const row of lowCoverageRows) {
        assert.doesNotMatch(row, /ranking-value-highlight|ranking-value-lowest-highlight/);
    }
    assert.match(body.innerHTML, /class="ranking-very-low-coverage" title="Mniej niż 50% dostępnych dni z danymi"/);
    assert.doesNotMatch(body.innerHTML, /data-station-id="rain-only"/);

    context.rankingPeriodType = 'yearly';
    context.renderPeriodRankingTable(
        container,
        'temperature',
        entries,
        'temperature',
        '°C',
        'temperature',
        { sort: 'value', direction: 'highest' },
        true
    );
    assert.match(body.innerHTML, /class="ranking-low-coverage" title="Mniej niż 50% dostępnych dni z danymi"/);
    assert.doesNotMatch(body.innerHTML, /ranking-very-low-coverage|ranking-medium-coverage/);
    context.rankingPeriodType = 'monthly';
});

test('Tavg minima are eligible for blue highlights and period map uses daily marker statuses', () => {
    assert.equal(context.shouldHighlightPeriodTemperatureMinimum('Tavg'), true);

    const layer = {
        clearLayers() {},
        addLayer() {}
    };
    let visible = false;
    const markerCalls = [];
    context.rankingPeriodMapLayer = layer;
    context.addDataToParamGroup = (...args) => markerCalls.push(args);
    context.map = {
        hasLayer: value => value === layer && visible,
        addLayer(value) { if (value === layer) visible = true; },
        removeLayer(value) { if (value === layer) visible = false; }
    };
    context.rankingPeriodType = 'monthly';
    context.updatePeriodRankingMapVisibility();
    assert.equal(visible, true);
    const entries = [
        { stationId: 'good', station: 'Dobra', status: 'ACTIVE', activityCheckFailed: false, temperature: 1.5, temperatureCoverage: 0.99, coordinates: [25, 54] },
        { stationId: 'threshold', station: 'Granica', status: 'ACTIVE', activityCheckFailed: false, temperature: 0.4, temperatureCoverage: 0.5, coordinates: [29, 58] },
        { stationId: 'low', station: 'Niepełna', status: 'ACTIVE', activityCheckFailed: false, temperature: 8, temperatureCoverage: 0.49, coordinates: [26, 55] },
        { stationId: 'rain-only', station: 'Tylko opady', status: 'ACTIVE', activityCheckFailed: false, temperature: null, precipitation: 4, temperatureCoverage: 0, coordinates: [27, 56] },
        { stationId: 'complete', station: 'Pełna', status: 'ACTIVE', activityCheckFailed: true, temperature: 4, temperatureCoverage: 1, coordinates: [30, 60] },
        { stationId: 'closed', station: 'Zamknięta', status: 'CLOSED', activityCheckFailed: false, temperature: 2, temperatureCoverage: 1, coordinates: [28, 57] }
    ];
    context.renderPeriodRankingMap(entries, {
        key: 'Tavg',
        shortName: 'Tavg',
        unit: '°C',
        category: 'temperature'
    }, 'styczeń 2026');

    assert.deepEqual(markerCalls.map(call => call[12]), ['incomplete', 'incomplete', 'missing', 'active', 'closed']);
    assert.deepEqual(markerCalls.map(call => call[13]), [true, true, false, true, false]);
    assert.deepEqual(markerCalls.map(call => call[9]), ['', 'min', '', 'max', '']);
    assert.deepEqual(markerCalls.map(call => call[4].join(',')), ['54,25', '58,29', '55,26', '60,30', '57,28']);
    assert.deepEqual(markerCalls.map(call => call[6].properties.Station_name), ['Dobra', 'Granica', 'Niepełna', 'Pełna', 'Zamknięta']);
    assert.equal(context.getPeriodMapMarkerStatus(entries[0]), 'incomplete');
    assert.equal(context.getPeriodMapMarkerStatus({ ...entries[0], activityCheckFailed: true }), 'incomplete');
    assert.equal(context.getPeriodMapMarkerStatus(entries[4]), 'active');
    assert.deepEqual(
        ['active', 'incomplete', 'missing', 'closed'].map(status => context.getMarkerStyle({}, 'Tavg', status).fillColor),
        ['#2ecc71', '#ffff00', '#e74c3c', '#b0b0b0']
    );

    context.rankingPeriodType = 'yearly';
    assert.equal(context.getPeriodMapMarkerStatus(entries[0]), 'active');
    assert.equal(context.getPeriodMapMarkerStatus(entries[4]), 'incomplete');
    context.updatePeriodRankingMapVisibility();
    assert.equal(visible, true);

    context.rankingPeriodType = 'daily';
    context.updatePeriodRankingMapVisibility();
    assert.equal(visible, false);
});

test('reference rankings use the 2001-2030 period', () => {
    assert.equal(
        context.getRankingPeriodOptions('reference').map(option => option.value).join(','),
        '2001-2030'
    );
});

test('monthly and yearly rankings exclude Ta, Tg, and Precip_24h', () => {
    const excluded = ['Ta', 'Tg', 'Precip_24h'];
    for (const type of ['monthly', 'yearly']) {
        const parameterKeys = context.getRankingParametersForPeriod(type).map(parameter => parameter.key);
        for (const key of excluded) assert.equal(parameterKeys.includes(key), false);
    }

    const select = { innerHTML: '', value: '' };
    const selectedKey = context.updateRankingParameterSelect(
        { querySelector: () => select },
        'monthly',
        'Ta'
    );
    assert.equal(selectedKey, 'Tavg');
    assert.equal(select.value, 'Tavg');
    assert.equal(select.innerHTML.includes('Precip_24h'), false);
});

test('monthly period controls select month and year independently, while yearly uses only the year', () => {
    context.availableDates = ['2025-11-30', '2026-02-01'];
    assert.equal(context.getRankingPeriodOptions('monthly', '2026').map(option => option.value).join(','), '02');
    assert.equal(context.getRankingPeriodOptions('monthly', '2025').map(option => option.value).join(','), '11');
    assert.equal(context.getRankingPeriodOptions('monthly', '2026')[0].label, 'Luty');
    const selects = {
        '[data-ranking-period-type]': { value: '' },
        '[data-ranking-month]': { value: '', innerHTML: '', disabled: false },
        '[data-ranking-year]': { value: '', innerHTML: '', disabled: false },
        '[data-ranking-period]': { value: '', innerHTML: '', disabled: false }
    };
    const fields = {
        '[data-ranking-month-field]': { hidden: true },
        '[data-ranking-year-field]': { hidden: true },
        '[data-ranking-period-field]': { hidden: true }
    };
    const container = { querySelector: selector => selects[selector] || fields[selector] };

    context.rankingPeriodType = 'monthly';
    context.updateRankingPeriodControls(container);
    assert.equal(selects['[data-ranking-month]'].value, '02');
    assert.equal(selects['[data-ranking-year]'].value, '2026');
    assert.equal(context.rankingPeriodValue, '2026-02');
    assert.equal(fields['[data-ranking-month-field]'].hidden, false);
    assert.equal(fields['[data-ranking-year-field]'].hidden, false);

    context.rankingPeriodType = 'yearly';
    context.rankingPeriodValue = '';
    context.updateRankingPeriodControls(container);
    assert.equal(selects['[data-ranking-year]'].value, '2026');
    assert.equal(fields['[data-ranking-month-field]'].hidden, true);
    assert.equal(fields['[data-ranking-year-field]'].hidden, false);
    assert.equal(fields['[data-ranking-period-field]'].hidden, true);
});
