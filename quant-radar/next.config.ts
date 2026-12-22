import type {NextConfig} from 'next';
const config:NextConfig={outputFileTracingIncludes:{'/api/pallas':['./data/pallas/*.json'],'/api/aurum':['./data/aurum/*.json'],'/api/panther-signals':['./data/sol-rvol/*.json.gz','./data/rusty-november/*.json.gz','./data/rusty-clean-runners.json'],'/api/intraday-boost-2':['./data/intraday-boost-2-dec2026.json.gz'],'/intraday-boost-2':['./data/intraday-boost-2-dec2026.json.gz'],'/api/neo':['./data/neo-dec2026.json.gz'],'/neo':['./data/neo-dec2026.json.gz']}};
export default config;
