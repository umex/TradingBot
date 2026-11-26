import logging
import requests
import pprint


#"https://openapi-sandbox.kucoin.com"

def get_contracts():
    response_object = requests.get("https://openapi-sandbox.kucoin.com/api/v1/symbols")
    #print(response_object.status_code, response_object.json())
    pprint.pprint(response_object.json())


get_contracts()
#print(get_contracts())
