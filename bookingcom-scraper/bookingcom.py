"""
This is an example web scraper for booking.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-bookingcom/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"

For example use instructions see ./run.py
"""
import json
import os
import re
import math
from collections import defaultdict
from typing import Dict, List, Optional, TypedDict
from urllib.parse import urlencode
from uuid import uuid4

from loguru import logger as log
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # Booking.com requires Anti Scraping Protection bypass feature:
    "unblocker": True,
    "country": "US",
}


class Location(TypedDict):
    b_max_los_data: dict
    b_show_entire_homes_checkbox: bool
    cc1: str
    cjk: bool
    dest_id: str
    dest_type: str
    label: str
    label1: str
    label2: str
    labels: list
    latitude: float
    lc: str
    longitude: float
    nr_homes: int
    nr_hotels: int
    nr_hotels_25: int
    photo_uri: str
    roundtrip: str
    rtl: bool
    value: str


class LocationSuggestions(TypedDict):
    results: List[Location]



SUGGESTION_OPTION = "#autocomplete-results li[role='option']"  # an entry of the search box's suggestions list
SIGN_IN_DIALOG_CLOSE = "button[aria-label='Dismiss sign-in info.']"  # close button of the sign-in offer dialog


def _retype_query_script(query: str) -> str:
    """enter the query again when no suggestion showed up: letters typed before the page's script took over the
    search box ask nothing, so set the value the way the box's own handling expects it (native setter + input event)"""
    value = json.dumps(query)
    return (
        f'if(!document.querySelector("{SUGGESTION_OPTION}")){{'
        "var field=document.querySelector(\"input[name='ss']\");"
        "var set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;"
        "if(field){set.call(field,'');field.dispatchEvent(new Event('input',{bubbles:true}));"
        f"set.call(field,{value});field.dispatchEvent(new Event('input',{{bubbles:true}}));}}}}"
    )


async def search_location_suggestions(query: str) -> LocationSuggestions:
    """scrape booking.com location suggestions to find location details for search scraping"""
    # booking.com's search box asks its graphql api for suggestions (the old autocomplete.json endpoint answers 403),
    # so type the query into the search box and read the page's own AutoComplete request
    result = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            "https://www.booking.com/",
            render_js=True,
            js_scenario=[
                {"wait_for_selector": {"selector": "input[name='ss']", "timeout": 10000}},
                # a sign-in offer dialog can open over the search box a few seconds after load: close it when it shows
                {"wait_for_selector": {"selector": SIGN_IN_DIALOG_CLOSE, "timeout": 5000, "ignore": True}},
                {"click": {"selector": SIGN_IN_DIALOG_CLOSE, "ignore_if_not_visible": True}},
                {"click": {"selector": "input[name='ss']", "ignore_if_not_visible": True}},
                {"fill": {"selector": "input[name='ss']", "value": query}},
                # wait for the suggestions dropdown (skipped when it does not show), then for the last answer to land
                {"wait_for_selector": {"selector": SUGGESTION_OPTION, "timeout": 10000, "ignore": True}},
                {"wait": 2000},
                # no suggestion yet: the query was typed before the box was live, enter it again and wait once more
                {"execute": {"script": _retype_query_script(query)}},
                {"wait_for_selector": {"selector": SUGGESTION_OPTION, "timeout": 10000, "ignore": True}},
                {"wait": 2000},
            ],
            **BASE_CONFIG,
        )
    )
    suggestions, answers = None, []
    for xhr in result.scrape_result["browser_data"].get("xhr_call") or []:
        # the box asks once per typed letter: keep the answer for the full query
        if '"AutoComplete"' in str(xhr.get("body")) and json.dumps(query, ensure_ascii=False) in str(xhr.get("body")):
            answer = xhr.get("response") or {}
            answers.append(answer.get("status"))
            # a challenge answer (202, no content) is not a list of suggestions
            if answer.get("status") == 200 and answer.get("body"):
                suggestions = json.loads(answer["body"])["data"]["autoCompleteSuggestions"]["results"]
    if suggestions is None:
        title = result.selector.xpath("//title/text()").get("").strip()
        raise ValueError(
            f"booking.com did not load location suggestions for {query!r} "
            f"(page title: {title!r}, suggestion request answers: {answers})"
        )
    # map the graphql suggestions to the fields of the old autocomplete.json results
    results = []
    for suggestion in suggestions:
        destination = suggestion.get("destination") or {}
        display, meta = suggestion.get("displayInfo") or {}, suggestion.get("metaData") or {}
        results.append(
            {
                "b_show_entire_homes_checkbox": display.get("showEntireHomesCheckbox"),
                "cc1": destination.get("countryCode"),
                "dest_id": destination.get("destId"),
                "dest_type": (destination.get("destType") or "").lower(),
                "label": display.get("label"),
                "label1": display.get("title"),
                "label2": display.get("subTitle"),
                "latitude": destination.get("latitude"),
                "lc": meta.get("langCode"),
                "longitude": destination.get("longitude"),
                "photo_uri": display.get("imageUrl"),
                "roundtrip": meta.get("roundTrip"),
                "value": display.get("label"),
            }
        )
    return {"results": results}


def retrieve_graphql_body(result: ScrapeApiResponse) -> List[Dict]:
    """parse the graphql search query from the HTML and return the full graphql body"""
    selector = result.selector
    script_data = selector.xpath("//script[@data-capla-store-data='apollo']/text()").get()
    json_script_data = json.loads(script_data)
    keys_list = list(json_script_data["ROOT_QUERY"]["searchQueries"].keys())
    second_key = keys_list[1]
    search_query_string = second_key[len("search("):-1]
    input_json_object = json.loads(search_query_string)
    return {
        "operationName": "FullSearch",
        "variables": {
            "input": input_json_object["input"],
            "carouselLowCodeExp": False
        },
        "extensions": {},
        "query": "query FullSearch($input: SearchQueryInput!, $carouselLowCodeExp: Boolean!) {\n  searchQueries {\n    search(input: $input) {\n      ...FullSearchFragment\n      __typename\n    }\n    __typename\n  }\n}\n\nfragment FullSearchFragment on SearchQueryOutput {\n  banners {\n    ...Banner\n    __typename\n  }\n  breadcrumbs {\n    ... on SearchResultsBreadcrumb {\n      ...SearchResultsBreadcrumb\n      __typename\n    }\n    ... on LandingPageBreadcrumb {\n      ...LandingPageBreadcrumb\n      __typename\n    }\n    __typename\n  }\n  carousels {\n    ...Carousel\n    __typename\n  }\n  destinationLocation {\n    ...DestinationLocation\n    __typename\n  }\n  entireHomesSearchEnabled\n  dateFlexibilityOptions {\n    enabled\n    __typename\n  }\n  flexibleDatesConfig {\n    broadDatesCalendar {\n      checkinMonths\n      los\n      startWeekdays\n      losType\n      __typename\n    }\n    dateFlexUseCase\n    dateRangeCalendar {\n      flexWindow\n      checkin\n      checkout\n      __typename\n    }\n    __typename\n  }\n  filters {\n    ...FilterData\n    __typename\n  }\n  filtersTrackOnView {\n    type\n    experimentHash\n    value\n    __typename\n  }\n  appliedFilterOptions {\n    ...FilterOption\n    __typename\n  }\n  recommendedFilterOptions {\n    ...FilterOption\n    __typename\n  }\n  pagination {\n    nbResultsPerPage\n    nbResultsTotal\n    __typename\n  }\n  tripTypes {\n    ...TripTypesData\n    __typename\n  }\n  results {\n    ...BasicPropertyData\n    ...MatchingUnitConfigurations\n    ...PropertyBlocks\n    ...BookerExperienceData\n    priceDisplayInfoIrene {\n      ...PriceDisplayInfoIrene\n      __typename\n    }\n    licenseDetails {\n      nextToHotelName\n      __typename\n    }\n    isTpiExclusiveProperty\n    propertyCribsAvailabilityLabel\n    mlBookingHomeTags\n    trackOnView {\n      experimentTag\n      __typename\n    }\n    __typename\n  }\n  searchMeta {\n    ...SearchMetadata\n    __typename\n  }\n  sorters {\n    option {\n      ...SorterFields\n      __typename\n    }\n    __typename\n  }\n  zeroResultsSection {\n    ...ZeroResultsSection\n    __typename\n  }\n  rocketmilesSearchUuid\n  previousSearches {\n    ...PreviousSearches\n    __typename\n  }\n  frontierThemes {\n    ...FrontierThemes\n    __typename\n  }\n  merchComponents {\n    ...MerchRegionIrene\n    __typename\n  }\n  wishlistData {\n    numProperties\n    __typename\n  }\n  seoThemes {\n    id\n    caption\n    __typename\n  }\n  __typename\n}\n\nfragment BasicPropertyData on SearchResultProperty {\n  acceptsWalletCredit\n  basicPropertyData {\n    accommodationTypeId\n    id\n    isTestProperty\n    location {\n      address\n      city\n      countryCode\n      __typename\n    }\n    pageName\n    ufi\n    photos {\n      main {\n        highResUrl {\n          relativeUrl\n          __typename\n        }\n        lowResUrl {\n          relativeUrl\n          __typename\n        }\n        highResJpegUrl {\n          relativeUrl\n          __typename\n        }\n        lowResJpegUrl {\n          relativeUrl\n          __typename\n        }\n        __typename\n      }\n      __typename\n    }\n    reviewScore: reviews {\n      score: totalScore\n      reviewCount: reviewsCount\n      totalScoreTextTag {\n        translation\n        __typename\n      }\n      showScore\n      secondaryScore\n      secondaryTextTag {\n        translation\n        __typename\n      }\n      showSecondaryScore\n      __typename\n    }\n    externalReviewScore: externalReviews {\n      score: totalScore\n      reviewCount: reviewsCount\n      showScore\n      totalScoreTextTag {\n        translation\n        __typename\n      }\n      __typename\n    }\n    starRating {\n      value\n      symbol\n      caption {\n        translation\n        __typename\n      }\n      tocLink {\n        translation\n        __typename\n      }\n      showAdditionalInfoIcon\n      __typename\n    }\n    isClosed\n    paymentConfig {\n      installments {\n        minPriceFormatted\n        maxAcceptCount\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  badges {\n    caption {\n      translation\n      __typename\n    }\n    closedFacilities {\n      startDate\n      endDate\n      __typename\n    }\n    __typename\n  }\n  customBadges {\n    showSkiToDoor\n    showBhTravelCreditBadge\n    showOnlineCheckinBadge\n    __typename\n  }\n  description {\n    text\n    __typename\n  }\n  displayName {\n    text\n    translationTag {\n      translation\n      __typename\n    }\n    __typename\n  }\n  geniusInfo {\n    benefitsCommunication {\n      header {\n        title\n        __typename\n      }\n      items {\n        title\n        __typename\n      }\n      __typename\n    }\n    geniusBenefits\n    geniusBenefitsData {\n      hotelCardHasFreeBreakfast\n      hotelCardHasFreeRoomUpgrade\n      sortedBenefits\n      __typename\n    }\n    showGeniusRateBadge\n    __typename\n  }\n  location {\n    displayLocation\n    mainDistance\n    publicTransportDistanceDescription\n    skiLiftDistance\n    beachDistance\n    nearbyBeachNames\n    beachWalkingTime\n    geoDistanceMeters\n    __typename\n  }\n  mealPlanIncluded {\n    mealPlanType\n    text\n    __typename\n  }\n  persuasion {\n    autoextended\n    geniusRateAvailable\n    highlighted\n    preferred\n    preferredPlus\n    showNativeAdLabel\n    nativeAdId\n    nativeAdsCpc\n    nativeAdsTracking\n    sponsoredAdsData {\n      isDsaCompliant\n      legalEntityName\n      sponsoredAdsDesign\n      __typename\n    }\n    __typename\n  }\n  policies {\n    showFreeCancellation\n    showNoPrepayment\n    enableJapaneseUsersSpecialCase\n    __typename\n  }\n  ribbon {\n    ribbonType\n    text\n    __typename\n  }\n  recommendedDate {\n    checkin\n    checkout\n    lengthOfStay\n    __typename\n  }\n  showGeniusLoginMessage\n  hostTraderLabel\n  soldOutInfo {\n    isSoldOut\n    messages {\n      text\n      __typename\n    }\n    alternativeDatesMessages {\n      text\n      __typename\n    }\n    __typename\n  }\n  nbWishlists\n  visibilityBoosterEnabled\n  showAdLabel\n  isNewlyOpened\n  propertySustainability {\n    isSustainable\n    tier {\n      type\n      __typename\n    }\n    facilities {\n      id\n      __typename\n    }\n    certifications {\n      name\n      __typename\n    }\n    chainProgrammes {\n      chainName\n      programmeName\n      __typename\n    }\n    levelId\n    __typename\n  }\n  seoThemes {\n    caption\n    __typename\n  }\n  relocationMode {\n    distanceToCityCenterKm\n    distanceToCityCenterMiles\n    distanceToOriginalHotelKm\n    distanceToOriginalHotelMiles\n    phoneNumber\n    __typename\n  }\n  bundleRatesAvailable\n  __typename\n}\n\nfragment Banner on Banner {\n  name\n  type\n  isDismissible\n  showAfterDismissedDuration\n  position\n  requestAlternativeDates\n  merchId\n  title {\n    text\n    __typename\n  }\n  imageUrl\n  paragraphs {\n    text\n    __typename\n  }\n  metadata {\n    key\n    value\n    __typename\n  }\n  pendingReviewInfo {\n    propertyPhoto {\n      lowResUrl {\n        relativeUrl\n        __typename\n      }\n      lowResJpegUrl {\n        relativeUrl\n        __typename\n      }\n      __typename\n    }\n    propertyName\n    urlAccessCode\n    __typename\n  }\n  nbDeals\n  primaryAction {\n    text {\n      text\n      __typename\n    }\n    action {\n      name\n      context {\n        key\n        value\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  secondaryAction {\n    text {\n      text\n      __typename\n    }\n    action {\n      name\n      context {\n        key\n        value\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  iconName\n  flexibleFilterOptions {\n    optionId\n    filterName\n    __typename\n  }\n  trackOnView {\n    type\n    experimentHash\n    value\n    __typename\n  }\n  dateFlexQueryOptions {\n    text {\n      text\n      __typename\n    }\n    action {\n      name\n      context {\n        key\n        value\n        __typename\n      }\n      __typename\n    }\n    isApplied\n    __typename\n  }\n  __typename\n}\n\nfragment Carousel on Carousel {\n  aggregatedCountsByFilterId\n  carouselId\n  position\n  contentType\n  hotelId\n  name\n  soldoutProperties\n  priority\n  themeId\n  frontierThemeIds\n  title {\n    text\n    __typename\n  }\n  slides {\n    captionText {\n      text\n      __typename\n    }\n    name\n    photoUrl\n    subtitle {\n      text\n      __typename\n    }\n    type\n    title {\n      text\n      __typename\n    }\n    action {\n      context {\n        key\n        value\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment DestinationLocation on DestinationLocation {\n  name {\n    text\n    __typename\n  }\n  inName {\n    text\n    __typename\n  }\n  countryCode\n  ufi\n  __typename\n}\n\nfragment FilterData on Filter {\n  trackOnView {\n    type\n    experimentHash\n    value\n    __typename\n  }\n  trackOnClick {\n    type\n    experimentHash\n    value\n    __typename\n  }\n  name\n  field\n  category\n  filterStyle\n  title {\n    text\n    translationTag {\n      translation\n      __typename\n    }\n    __typename\n  }\n  subtitle\n  options {\n    parentId\n    genericId\n    trackOnView {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnClick {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnSelect {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnDeSelect {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnViewPopular {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnClickPopular {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnSelectPopular {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnDeSelectPopular {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    ...FilterOption\n    __typename\n  }\n  filterLayout {\n    isCollapsable\n    collapsedCount\n    __typename\n  }\n  stepperOptions {\n    min\n    max\n    default\n    selected\n    title {\n      text\n      translationTag {\n        translation\n        __typename\n      }\n      __typename\n    }\n    field\n    labels {\n      text\n      translationTag {\n        translation\n        __typename\n      }\n      __typename\n    }\n    trackOnView {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnClick {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnSelect {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnDeSelect {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnClickDecrease {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnClickIncrease {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnDecrease {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    trackOnIncrease {\n      type\n      experimentHash\n      value\n      __typename\n    }\n    __typename\n  }\n  sliderOptions {\n    min\n    max\n    minSelected\n    maxSelected\n    minPriceStep\n    minSelectedFormatted\n    currency\n    histogram\n    selectedRange {\n      translation\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment FilterOption on Option {\n  optionId: id\n  count\n  selected\n  urlId\n  source\n  additionalLabel {\n    text\n    translationTag {\n      translation\n      __typename\n    }\n    __typename\n  }\n  value {\n    text\n    translationTag {\n      translation\n      __typename\n    }\n    __typename\n  }\n  starRating {\n    value\n    symbol\n    caption {\n      translation\n      __typename\n    }\n    showAdditionalInfoIcon\n    __typename\n  }\n  __typename\n}\n\nfragment LandingPageBreadcrumb on LandingPageBreadcrumb {\n  destType\n  name\n  urlParts\n  __typename\n}\n\nfragment MatchingUnitConfigurations on SearchResultProperty {\n  matchingUnitConfigurations {\n    commonConfiguration {\n      name\n      unitId\n      bedConfigurations {\n        beds {\n          count\n          type\n          __typename\n        }\n        nbAllBeds\n        __typename\n      }\n      nbAllBeds\n      nbBathrooms\n      nbBedrooms\n      nbKitchens\n      nbLivingrooms\n      nbUnits\n      unitTypeNames {\n        translation\n        __typename\n      }\n      localizedArea {\n        localizedArea\n        unit\n        __typename\n      }\n      __typename\n    }\n    unitConfigurations {\n      name\n      unitId\n      bedConfigurations {\n        beds {\n          count\n          type\n          __typename\n        }\n        nbAllBeds\n        __typename\n      }\n      apartmentRooms {\n        config {\n          roomId: id\n          roomType\n          bedTypeId\n          bedCount: count\n          __typename\n        }\n        roomName: tag {\n          tag\n          translation\n          __typename\n        }\n        __typename\n      }\n      nbAllBeds\n      nbBathrooms\n      nbBedrooms\n      nbKitchens\n      nbLivingrooms\n      nbUnits\n      unitTypeNames {\n        translation\n        __typename\n      }\n      localizedArea {\n        localizedArea\n        unit\n        __typename\n      }\n      unitTypeId\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment PropertyBlocks on SearchResultProperty {\n  blocks {\n    blockId {\n      roomId\n      occupancy\n      policyGroupId\n      packageId\n      mealPlanId\n      bundleId\n      __typename\n    }\n    finalPrice {\n      amount\n      currency\n      __typename\n    }\n    originalPrice {\n      amount\n      currency\n      __typename\n    }\n    onlyXLeftMessage {\n      tag\n      variables {\n        key\n        value\n        __typename\n      }\n      translation\n      __typename\n    }\n    freeCancellationUntil\n    hasCrib\n    blockMatchTags {\n      childStaysForFree\n      __typename\n    }\n    thirdPartyInventoryContext {\n      isTpiBlock\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment PriceDisplayInfoIrene on PriceDisplayInfoIrene {\n  badges {\n    name {\n      translation\n      __typename\n    }\n    tooltip {\n      translation\n      __typename\n    }\n    style\n    identifier\n    __typename\n  }\n  chargesInfo {\n    translation\n    __typename\n  }\n  displayPrice {\n    copy {\n      translation\n      __typename\n    }\n    amountPerStay {\n      amount\n      amountRounded\n      amountUnformatted\n      currency\n      __typename\n    }\n    __typename\n  }\n  priceBeforeDiscount {\n    copy {\n      translation\n      __typename\n    }\n    amountPerStay {\n      amount\n      amountRounded\n      amountUnformatted\n      currency\n      __typename\n    }\n    __typename\n  }\n  rewards {\n    rewardsList {\n      termsAndConditions\n      amountPerStay {\n        amount\n        amountRounded\n        amountUnformatted\n        currency\n        __typename\n      }\n      breakdown {\n        productType\n        amountPerStay {\n          amount\n          amountRounded\n          amountUnformatted\n          currency\n          __typename\n        }\n        __typename\n      }\n      __typename\n    }\n    rewardsAggregated {\n      amountPerStay {\n        amount\n        amountRounded\n        amountUnformatted\n        currency\n        __typename\n      }\n      copy {\n        translation\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  useRoundedAmount\n  discounts {\n    amount {\n      amount\n      amountRounded\n      amountUnformatted\n      currency\n      __typename\n    }\n    name {\n      translation\n      __typename\n    }\n    description {\n      translation\n      __typename\n    }\n    itemType\n    productId\n    __typename\n  }\n  excludedCharges {\n    excludeChargesAggregated {\n      copy {\n        translation\n        __typename\n      }\n      amountPerStay {\n        amount\n        amountRounded\n        amountUnformatted\n        currency\n        __typename\n      }\n      __typename\n    }\n    excludeChargesList {\n      chargeMode\n      chargeInclusion\n      chargeType\n      amountPerStay {\n        amount\n        amountRounded\n        amountUnformatted\n        currency\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  taxExceptions {\n    shortDescription {\n      translation\n      __typename\n    }\n    longDescription {\n      translation\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment BookerExperienceData on SearchResultProperty {\n  bookerExperienceContentUIComponentProps {\n    ... on BookerExperienceContentLoyaltyBadgeListProps {\n      badges {\n        variant\n        key\n        title\n        popover\n        logoSrc\n        logoAlt\n        __typename\n      }\n      __typename\n    }\n    ... on BookerExperienceContentFinancialBadgeProps {\n      paymentMethod\n      backgroundColor\n      hideAccepted\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment SearchMetadata on SearchMeta {\n  availabilityInfo {\n    hasLowAvailability\n    unavailabilityPercent\n    totalAvailableNotAutoextended\n    __typename\n  }\n  boundingBoxes {\n    swLat\n    swLon\n    neLat\n    neLon\n    type\n    __typename\n  }\n  childrenAges\n  dates {\n    checkin\n    checkout\n    lengthOfStayInDays\n    __typename\n  }\n  destId\n  destType\n  guessedLocation {\n    destId\n    destType\n    destName\n    __typename\n  }\n  maxLengthOfStayInDays\n  nbRooms\n  nbAdults\n  nbChildren\n  userHasSelectedFilters\n  customerValueStatus\n  isAffiliateBookingOwned\n  affiliatePartnerChannelId\n  affiliateVerticalType\n  geniusLevel\n  __typename\n}\n\nfragment SearchResultsBreadcrumb on SearchResultsBreadcrumb {\n  destId\n  destType\n  name\n  __typename\n}\n\nfragment SorterFields on SorterOption {\n  type: name\n  captionTranslationTag {\n    translation\n    __typename\n  }\n  tooltipTranslationTag {\n    translation\n    __typename\n  }\n  isSelected: selected\n  __typename\n}\n\nfragment TripTypesData on TripTypes {\n  beach {\n    isBeachUfi\n    isEnabledBeachUfi\n    __typename\n  }\n  ski {\n    isSkiExperience\n    isSkiScaleUfi\n    __typename\n  }\n  __typename\n}\n\nfragment ZeroResultsSection on ZeroResultsSection {\n  title {\n    text\n    __typename\n  }\n  primaryAction {\n    text {\n      text\n      __typename\n    }\n    action {\n      name\n      __typename\n    }\n    __typename\n  }\n  paragraphs {\n    text\n    __typename\n  }\n  type\n  __typename\n}\n\nfragment PreviousSearches on PreviousSearch {\n  childrenAges\n  __typename\n}\n\nfragment FrontierThemes on FrontierTheme {\n  id\n  name\n  selected\n  __typename\n}\n\nfragment MerchRegionIrene on MerchComponentsResultIrene {\n  regions {\n    id\n    components {\n      ... on PromotionalBannerIrene {\n        promotionalBannerCampaignId\n        contentArea {\n          title {\n            ... on PromotionalBannerSimpleTitleIrene {\n              value\n              __typename\n            }\n            __typename\n          }\n          subTitle {\n            ... on PromotionalBannerSimpleSubTitleIrene {\n              value\n              __typename\n            }\n            __typename\n          }\n          caption {\n            ... on PromotionalBannerSimpleCaptionIrene {\n              value\n              __typename\n            }\n            ... on PromotionalBannerCountdownCaptionIrene {\n              campaignEnd\n              __typename\n            }\n            __typename\n          }\n          buttons {\n            variant\n            cta {\n              ariaLabel\n              text\n              targetLanding {\n                ... on OpenContextSheet {\n                  sheet {\n                    ... on WebContextSheet {\n                      title\n                      body {\n                        items {\n                          ... on ContextSheetTextItem {\n                            text\n                            __typename\n                          }\n                          ... on ContextSheetList {\n                            items {\n                              text\n                              __typename\n                            }\n                            __typename\n                          }\n                          __typename\n                        }\n                        __typename\n                      }\n                      buttons {\n                        variant\n                        cta {\n                          text\n                          ariaLabel\n                          targetLanding {\n                            ... on DirectLinkLanding {\n                              urlPath\n                              queryParams {\n                                name\n                                value\n                                __typename\n                              }\n                              __typename\n                            }\n                            ... on LoginLanding {\n                              stub\n                              __typename\n                            }\n                            ... on DeeplinkLanding {\n                              urlPath\n                              queryParams {\n                                name\n                                value\n                                __typename\n                              }\n                              __typename\n                            }\n                            ... on ResolvedLinkLanding {\n                              url\n                              __typename\n                            }\n                            __typename\n                          }\n                          __typename\n                        }\n                        __typename\n                      }\n                      __typename\n                    }\n                    __typename\n                  }\n                  __typename\n                }\n                ... on SearchResultsLandingIrene {\n                  destType\n                  destId\n                  checkin\n                  checkout\n                  nrAdults\n                  nrChildren\n                  childrenAges\n                  nrRooms\n                  filters {\n                    name\n                    value\n                    __typename\n                  }\n                  __typename\n                }\n                ... on DirectLinkLandingIrene {\n                  urlPath\n                  queryParams {\n                    name\n                    value\n                    __typename\n                  }\n                  __typename\n                }\n                ... on LoginLandingIrene {\n                  stub\n                  __typename\n                }\n                ... on DeeplinkLandingIrene {\n                  urlPath\n                  queryParams {\n                    name\n                    value\n                    __typename\n                  }\n                  __typename\n                }\n                ... on SorterLandingIrene {\n                  sorterName\n                  __typename\n                }\n                __typename\n              }\n              __typename\n            }\n            __typename\n          }\n          __typename\n        }\n        designVariant {\n          ... on DesktopPromotionalFullBleedImageIrene {\n            image: image {\n              id\n              url(width: 814, height: 138)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on DesktopPromotionalImageLeftIrene {\n            imageOpt: image {\n              id\n              url(width: 248, height: 248)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on DesktopPromotionalImageRightIrene {\n            imageOpt: image {\n              id\n              url(width: 248, height: 248)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalFullBleedImageIrene {\n            image: image {\n              id\n              url(width: 358, height: 136)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalImageLeftIrene {\n            imageOpt: image {\n              id\n              url(width: 128, height: 128)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalImageRightIrene {\n            imageOpt: image {\n              id\n              url(width: 128, height: 128)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalImageTopIrene {\n            imageOpt: image {\n              id\n              url(width: 128, height: 128)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalIllustrationLeftIrene {\n            imageOpt: image {\n              id\n              url(width: 200, height: 200)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          ... on MdotPromotionalIllustrationRightIrene {\n            imageOpt: image {\n              id\n              url(width: 200, height: 200)\n              alt\n              overlayGradient\n              primaryColorHex\n              __typename\n            }\n            colorScheme\n            signature\n            __typename\n          }\n          __typename\n        }\n        __typename\n      }\n      ... on MerchCarouselIrene @include(if: $carouselLowCodeExp) {\n        carouselCampaignId\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n"
    }


def retrieve_search_data(result: ScrapeApiResponse) -> Dict:
    """parse the first page search data (results and pagination) from the apollo data store embedded in the page"""
    script_data = result.selector.xpath("//script[@data-capla-store-data='apollo']/text()").get()
    apollo = json.loads(script_data)
    keys_list = list(apollo["ROOT_QUERY"]["searchQueries"].keys())
    # the second key holds the actual search query result (same convention as retrieve_graphql_body)
    return apollo["ROOT_QUERY"]["searchQueries"][keys_list[1]]


def generate_graphql_request(url_params: str, body: Dict, offset: int, session: Optional[str] = None):
    """create a scrape config for the search graphql request"""
    body["variables"]["input"]["pagination"]["offset"] = offset
    return ScrapeConfig(
        "https://www.booking.com/dml/graphql?" + url_params,
            headers={
                "accept":"*/*",
                "cache-control":"no-cache",
                "content-type": "application/json",
                "origin":"https://www.booking.com",
                "pragma":"no-cache",
                "priority":"u=1, i",
                "referer":"https://www.booking.com/searchresults.en-gb.html?" + url_params,
            },
        data=body,
        method="POST",
        session=session,
        **BASE_CONFIG,
    )


def parse_graphql_response(response: ScrapeApiResponse) -> List[Dict]:
    """parse the search results from the graphql response"""
    data = json.loads(response.content)
    parsed_data = data["data"]["searchQueries"]["search"]["results"]
    return parsed_data


async def scrape_search(
    query,
    checkin: str = "",  # e.g. 2023-05-30
    checkout: str = "",  # e.g. 2023-06-26
    number_of_rooms=1,
    max_pages: Optional[int] = None,
) -> List[Dict]:
    """Scrape booking.com search"""
    log.info(f"scraping search for {query} {checkin}-{checkout}")
    # first we must find destination details from provided query
    # for that scrape suggestions from booking.com autocomplete and take the first one
    location_suggestions = await search_location_suggestions(query)
    destination = location_suggestions["results"][0]
    url_params = urlencode(
        {
            "ss": destination["value"],
            "ssne": destination["value"],
            "ssne_untouched": destination["value"],
            "checkin": checkin,
            "checkout": checkout,
            "no_rooms": number_of_rooms,
            "dest_id": destination["dest_id"],
            "dest_type": destination["dest_type"],
            "efdco": 1,
            "group_adults": 1,
            "group_children": 0,
            "lang": "en-gb",
            "sb": 1,
            "sb_travel_purpose": "leisure",
            "src": "index",
            "src_elem": "sb",
        }
    )
    search_url = "https://www.booking.com/searchresults.en-gb.html?" + url_params
    # first scrape the first page and find total amount of pages
    # use a session so the graphql pages share the first page's cookies and IP,
    # otherwise booking.com ranks results differently per request and pages overlap
    session = uuid4().hex
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(search_url, session=session, **BASE_CONFIG))
    # booking.com sometimes answers with an AWS WAF challenge page: 200, but without the apollo data
    apollo_data = first_page.selector.xpath("//script[@data-capla-store-data='apollo']/text()").get()
    if not apollo_data:
        raise Exception("booking.com returned an anti-bot challenge page instead of search results")
    # and sometimes with a results page without results ("0 properties are available ..."), which has no search data
    if '"searchQueries"' not in apollo_data:
        heading = " ".join(first_page.selector.xpath("//h1//text()").getall()).strip()
        raise ValueError(f"booking.com returned a results page without search results for {query!r}: {heading!r}")
    search_data = retrieve_search_data(first_page)
    # the first page size varies (15, 20 or 25 results), while the graphql api accepts any page size,
    # so request pages with a fixed size of 25 results. Offsets must be a multiple of the page size,
    # otherwise the graphql api returns truncated pages.
    _page_size = 25
    _total_results = int(search_data["pagination"]["nbResultsTotal"])
    if not _total_results and search_data.get("results"):
        # the page sometimes embeds results with a total of 0: read the count from its heading ("Malta: 321 properties found")
        heading = " ".join(first_page.selector.xpath("//h1//text()").getall())
        found = re.search(r"([\d,]+)\s+propert", heading)
        _total_results = int(found.group(1).replace(",", "")) if found else len(search_data["results"])
    if max_pages and max_pages * _page_size < _total_results:
        _total_results = max_pages * _page_size

    data = []
    # request every page through the graphql api, including the first one: the results embedded in the page
    # carry extra fields, and mixing them would give the first page a different shape than the others
    offsets = list(range(0, _total_results, _page_size))
    body = retrieve_graphql_body(first_page)
    body["variables"]["input"]["pagination"]["rowsPerPage"] = _page_size
    to_scrape = [generate_graphql_request(url_params, body, offset, session) for offset in offsets]
    log.info(f"scraping search results from the graphql api: {len(to_scrape)} pages to request")
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        try:
            data.extend(parse_graphql_response(response))
        except Exception as e:
            log.error("Failed to parse search results: {}", e)

    # the same property can appear on multiple pages
    unique_data = {}
    for result in data:
        unique_data.setdefault(result.get("basicPropertyData", {}).get("id"), result)
    data = list(unique_data.values())
    log.success(f"scraped {len(data)} results from search pages")
    return data
       

class PriceData(TypedDict):
    checkin: str
    min_length_of_stay: int
    avg_price_pretty: str
    available: int
    avg_price_raw: float
    length_of_stay: int
    price_pretty: str
    price: float


class Hotel(TypedDict):
    url: str
    id: str
    description: str
    address: str
    images: List[str]
    lat: str
    lng: str
    features: Dict[str, List[str]]
    price: List[PriceData]


def parse_hotel(result: ScrapeApiResponse) -> Hotel:
    log.debug("parsing hotel page: {}", result.context["url"])
    sel = result.selector
    features = defaultdict(list)
    for wrapper in sel.css('[data-testid="property-most-popular-facilities-wrapper"]'):
        header = wrapper.css("h3 ::text").get("").strip()
        feats = [f.strip() for f in wrapper.css("li ::text").getall() if f.strip()]
        if header and feats:
            features[header] = feats

    css = lambda selector, sep="": sep.join(sel.css(selector).getall()).strip()
    lat, lng = sel.xpath("//div[@data-testid='PropertyHeaderAddressDesktop-wrapper']//a/@data-atlas-latlng").get().split(",")
    id = re.findall(r"b_hotel_id:\s*'(.+?)'", result.content)
    data = {
        "url": result.context["url"],
        "id": id[0] if id else None,
        "title": sel.css(".pp-header__title::text").get(),  # the hotel name heading (the first h2 is "Availability")
        "description": css('[data-capla-component-boundary="b-property-web-property-page/PropertyDescriptionDesktop"] ::text', "\n"),
        "address": sel.xpath("//div[@data-testid='PropertyHeaderAddressDesktop-wrapper']//button/div/text()").get(),
        "images": sel.css("#photo_wrapper img::attr(src)").getall(),
        "lat": lat,
        "lng": lng,
        "features": dict(features),
    }
    return data


async def scrape_hotel(url: str, checkin: str, price_n_days=61) -> Hotel:
    """
    Scrape Booking.com hotel data and pricing information.
    """
    # first scrape hotel info details
    # note: we are using scrapfly session here as both info and pricing requests
    #       have to be from the same IP address/session
    if BASE_CONFIG.get("cache"):
        raise Exception("scrapfly cache cannot be used with sessions when scraping hotel data")
    log.info(f"scraping hotel {url} {checkin} with {price_n_days} days of pricing data")
    session = str(uuid4()).replace("-", "")
    result = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url,
            render_js=True,
            rendering_wait=3000,
            session=session,
            **BASE_CONFIG,
            auto_scroll=True
        )
    )
    hotel = parse_hotel(result)

    # To scrape price we'll be calling Booking.com's graphql service
    # in particular we'll be calling AvailabilityCalendar query
    # first, extract hotel variables:
    _hotel_country = re.findall(r'hotelCountry:\s*"(.+?)"', result.content)[0]
    _hotel_name = re.findall(r'hotelName:\s*"(.+?)"', result.content)[0]
    _csrf_token = re.findall(r"b_csrf_token:\s*'(.+?)'", result.content)[0]
    # then create graphql query
    gql_body = json.dumps(
        {
            "operationName": "AvailabilityCalendar",
            # hotel varialbes go here
            # you can adjust number of adults, room number etc.
            "variables": {
                "input": {
                    "travelPurpose": 2,
                    "pagenameDetails": {
                        "countryCode": _hotel_country,
                        "pagename": _hotel_name,
                    },
                    "searchConfig": {
                        "searchConfigDate": {
                            "startDate": checkin,
                            "amountOfDays": price_n_days,
                        },
                        "nbAdults": 2,
                        "nbRooms": 1,
                    },
                }
            },
            "extensions": {},
            # this is the query itself, don't alter it
            "query": "query AvailabilityCalendar($input: AvailabilityCalendarQueryInput!) {\n  availabilityCalendar(input: $input) {\n    ... on AvailabilityCalendarQueryResult {\n      hotelId\n      days {\n        available\n        avgPriceFormatted\n        checkin\n        minLengthOfStay\n        __typename\n      }\n      __typename\n    }\n    ... on AvailabilityCalendarQueryError {\n      message\n      __typename\n    }\n    __typename\n  }\n}\n",
        },
        # note: this removes unnecessary whitespace in JSON output
        separators=(",", ":"),
    )
    # scrape booking graphql
    result_price = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            "https://www.booking.com/dml/graphql?lang=en-gb",
            method="POST",
            body=gql_body,
            session=session,
            # note that we need to set headers to avoid being blocked
            headers={
                "content-type": "application/json",
                "x-booking-csrf-token": _csrf_token,
                "referer": result.context["url"],
                "origin": "https://www.booking.com",
            },
            **BASE_CONFIG,
        )
    )
    price_data = json.loads(result_price.content)
    hotel["price"] = price_data["data"]["availabilityCalendar"]["days"]
    return hotel


# static graphql query for the hotel review list
_REVIEW_LIST_QUERY = (
    "query ReviewList($input: ReviewListFrontendInput!, "
    "$shouldShowReviewListPhotoAltText: Boolean = false) {\n"
    "  reviewListFrontend(input: $input) {\n"
    "    ... on ReviewListFrontendResult {\n"
    "      ratingScores { name translation value "
    "ufiScoresAverage { ufiScoreLowerBound ufiScoreHigherBound __typename } __typename }\n"
    "      topicFilters { id name isSelected translation { id name __typename } __typename }\n"
    "      reviewScoreFilter { name value count __typename }\n"
    "      languageFilter { name value count countryFlag __typename }\n"
    "      timeOfYearFilter { name value count __typename }\n"
    "      customerTypeFilter { count name value __typename }\n"
    "      roomTypeFilter { name roomTypeId count roomIds __typename }\n"
    "      reviewCard {\n"
    "        reviewUrl\n"
    "        guestDetails { username avatarUrl countryCode countryName avatarColor "
    "showCountryFlag anonymous guestTypeTranslation __typename }\n"
    "        bookingDetails { customerType roomId roomType { id name __typename } "
    "checkoutDate checkinDate numNights stayStatus __typename }\n"
    "        reviewedDate isTranslatable helpfulVotesCount reviewScore\n"
    "        textDetails { title positiveText negativeText textTrivialFlag lang __typename }\n"
    "        isApproved\n"
    "        partnerReply { reply __typename }\n"
    "        positiveHighlights { start end __typename }\n"
    "        negativeHighlights { start end __typename }\n"
    "        editUrl\n"
    "        photos { id urls { size url __typename } kind "
    "mlTagHighestProbability @include(if: $shouldShowReviewListPhotoAltText) __typename }\n"
    "        __typename\n"
    "      }\n"
    "      reviewsCount\n"
    "      sorters { name value __typename }\n"
    "      __typename\n"
    "    }\n"
    "    ... on ReviewsFrontendError { statusCode message __typename }\n"
    "    __typename\n"
    "  }\n"
    "}\n"
)


def _extract_hotel_meta(html: str) -> Dict:
    """pull hotel_id, ufi, country code and review score from the rendered hotel page"""
    def _find(pattern: str, default=None, cast=str):
        m = re.search(pattern, html)
        return cast(m.group(1)) if m else default

    hotel_id = _find(r"b_hotel_id\s*:\s*['\"]?(\d+)", cast=int)
    ufi = _find(r"b_ufi\s*:\s*['\"]?(-?\d+)", cast=int)
    country_code = _find(r"['\"]?b_countrycode['\"]?\s*:\s*['\"]([a-z]{2})['\"]") \
        or _find(r"b_hotel_country_code\s*:\s*['\"]([a-z]{2})['\"]") \
        or _find(r"b_country\s*:\s*['\"]([a-z]{2})['\"]")
    hotel_score = _find(
        r"data-review-score=['\"]([\d.]+)['\"]", default=0.0, cast=float
    ) or _find(r"reviewScore['\"]?\s*:\s*([\d.]+)", default=0.0, cast=float)

    if hotel_id is None or ufi is None:
        raise ValueError(
            f"could not extract hotel meta from page (hotel_id={hotel_id}, ufi={ufi})"
        )
    return {
        "hotel_id": hotel_id,
        "ufi": ufi,
        "country_code": country_code or "",
        "hotel_score": float(hotel_score or 0.0),
    }


def _build_review_list_body(meta: Dict, skip: int = 0, limit: int = 10) -> Dict:
    """build a /dml/graphql ReviewList request body for the given hotel"""
    return {
        "operationName": "ReviewList",
        "variables": {
            "shouldShowReviewListPhotoAltText": True,
            "input": {
                "hotelId": meta["hotel_id"],
                "ufi": meta["ufi"],
                "hotelCountryCode": meta["country_code"],
                "sorter": "MOST_RELEVANT",
                "filters": {"text": ""},
                "skip": skip,
                "limit": limit,
                "hotelScore": meta["hotel_score"],
                "upsortReviewUrl": "",
                "searchFeatures": {"destId": meta["ufi"], "destType": "CITY"},
            },
        },
        "extensions": {},
        "query": _REVIEW_LIST_QUERY,
    }


async def scrape_hotel_reviews(url: str, max_pages: Optional[int] = None) -> List[Dict]:
    """scrape hotel review data"""
    reviews_data = []
    reviews_page_url = url + "?force_referer=#tab-reviews"
    session_id = str(uuid4()).replace("-", "")
    log.info(f"scraping the main reviews page for the url {url} before scraping the graphql api")
    main_reviews_page = await SCRAPFLY.async_scrape(
        ScrapeConfig(reviews_page_url, **BASE_CONFIG, render_js=True, rendering_wait=25000, session=session_id)
    )

    meta = _extract_hotel_meta(main_reviews_page.content)
    _csrf_token = re.findall(r"b_csrf_token:\s*'(.+?)'", main_reviews_page.content)[0]

    gql_headers = {
        "content-type": "application/json",
        "x-booking-csrf-token": _csrf_token,
        "referer": main_reviews_page.context["url"],
        "origin": "https://www.booking.com",
    }

    # explicit GraphQL POST to fetch the total review count before paginating
    count_response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            "https://www.booking.com/dml/graphql?lang=en-gb",
            method="POST",
            body=json.dumps(_build_review_list_body(meta, skip=0)),
            session=session_id,
            headers=gql_headers,
            **BASE_CONFIG,
        )
    )
    count_data = json.loads(count_response.content)["data"]["reviewListFrontend"]
    total_review_count = int(count_data["reviewsCount"])
    # the count request is also the first reviews page (skip=0): keep its reviews instead of asking for it again
    reviews_data.extend(count_data["reviewCard"])
    total_review_pages = math.ceil(total_review_count / 10)

    if max_pages is None or max_pages > total_review_pages:
        max_pages = total_review_pages

    log.info(f"scraping {max_pages} review pages concurrently using the graphql api")

    remaining_pages = [
        ScrapeConfig(
            "https://www.booking.com/dml/graphql?lang=en-gb",
            method="POST",
            body=json.dumps(_build_review_list_body(meta, skip=offset)),
            session=session_id,
            headers=gql_headers,
            **BASE_CONFIG,
        )
        for offset in range(10, max_pages * 10, 10)
    ]

    async for response in SCRAPFLY.concurrent_scrape(remaining_pages):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        reviews_data.extend(json.loads(response.content)["data"]["reviewListFrontend"]["reviewCard"])

    log.success(f"scraped {len(reviews_data)} reviews from the hotel reviews api for the url {url}")
    return reviews_data