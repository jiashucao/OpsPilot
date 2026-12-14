import {defineConfig} from '@playwright/test';
export default defineConfig({testDir:'./tests',outputDir:'../results/browser-tests',use:{baseURL:process.env.OPSPILOT_TEST_URL || 'http://127.0.0.1:8000',browserName:'chromium',channel:'chrome',headless:true},reporter:'list'});
